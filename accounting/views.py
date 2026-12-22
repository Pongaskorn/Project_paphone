import calendar
import csv
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import role_required
from inventory.models import Part, TicketPart
from repairs.models import RepairTicket

from .forms import RepairRecordForm
from .models import RepairRecord, line_cost, line_total

# บัญชีงานซ่อม: เจ้าของร้านเท่านั้น (แอดมิน/ช่าง/ลูกค้า ได้ 403)
manager_required = role_required("owner", login_url="accounts:admin_login")

ZERO = Decimal("0")
MONTHS_TH = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]


def _shift_month(d, delta):
    """เลื่อนวันที่ 1 ของเดือนไปข้างหน้า/ถอยหลัง delta เดือน"""
    idx = d.year * 12 + (d.month - 1) + delta
    return date(idx // 12, idx % 12 + 1, 1)


def _month_label(d):
    return f"{MONTHS_TH[d.month - 1]} {d.year + 543}"


def _period(request):
    """คืน (start, end, key, label)  key = 'YYYY-MM' หรือ 'all'"""
    raw = request.GET.get("month", "")
    if raw == "all":
        return None, None, "all", "ทั้งหมด"
    today = timezone.localdate()
    try:
        y, m = raw.split("-")
        first = date(int(y), int(m), 1)
        if not 2000 <= first.year <= 2100:
            raise ValueError
    except (ValueError, TypeError):
        first = today.replace(day=1)
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return first, last, first.strftime("%Y-%m"), _month_label(first)


def _filtered(request):
    """รายการตามเดือน + ค้นหา (ใช้ร่วมกันระหว่างหน้ารายการกับ export CSV)"""
    start, end, key, label = _period(request)
    in_period = RepairRecord.objects.completed()
    if start:
        in_period = in_period.filter(completed_date__range=(start, end))

    q = request.GET.get("q", "").strip()
    rows = in_period
    if q:
        rows = rows.filter(
            Q(ticket__ticket_code__icontains=q)
            | Q(ticket__customer_name__icontains=q)
            | Q(ticket__device_model__icontains=q)
            | Q(note__icontains=q)
        )
    rows = rows.with_totals().select_related("ticket").prefetch_related("ticket__parts_used__part")
    return in_period, rows, {"start": start, "end": end, "key": key, "label": label, "q": q}


def _parts_of(in_period):
    return TicketPart.objects.filter(ticket__repair_record__in=in_period.order_by().values("pk"))


def _totals(in_period):
    """รายรับ = ค่าแรง + ค่าอะไหล่ที่คิดลูกค้า · รายจ่าย = ต้นทุนอะไหล่ที่ใช้ · กำไร = รายรับ - รายจ่าย"""
    labor = in_period.aggregate(s=Sum("labor_fee"))["s"] or ZERO
    parts = _parts_of(in_period).aggregate(sell=Sum(line_total()), cost=Sum(line_cost()))
    sell, cost = parts["sell"] or ZERO, parts["cost"] or ZERO
    income = labor + sell
    return {
        "jobs": in_period.aggregate(n=Count("id"))["n"],
        "labor": labor,
        "parts_income": sell,
        "income": income,
        "expense": cost,
        "profit": income - cost,
    }


def _pct(value, total):
    return round(value / total * 100) if total else 0


def _income_breakdown(totals):
    rows = [("ค่าแรง/ค่าบริการ", totals["labor"]), ("ค่าอะไหล่", totals["parts_income"])]
    return [{"label": l, "total": v, "percent": _pct(v, totals["income"])} for l, v in rows if v]


def _expense_breakdown(in_period, total):
    """รายจ่าย = ต้นทุนอะไหล่ แยกตามหมวดอะไหล่"""
    rows = (
        _parts_of(in_period).order_by().values("part__category").annotate(total=Sum(line_cost())).order_by("-total")
    )
    return [
        {"label": Part.Category(r["part__category"]).label, "total": r["total"], "percent": _pct(r["total"], total)}
        for r in rows
        if r["total"]
    ]


def _trend(end_month_first):
    """รายรับ/รายจ่าย/กำไร ย้อนหลัง 6 เดือน (นับถึงเดือนที่เลือก)"""
    first = _shift_month(end_month_first, -5)
    last = end_month_first.replace(day=calendar.monthrange(end_month_first.year, end_month_first.month)[1])
    labor_rows = (
        RepairRecord.objects.completed()
        .filter(completed_date__range=(first, last))
        .annotate(m=TruncMonth("completed_date"))
        .order_by()
        .values("m")
        .annotate(total=Sum("labor_fee"))
    )
    parts_rows = (
        TicketPart.objects.filter(
            ticket__status="completed", ticket__repair_record__completed_date__range=(first, last)
        )
        .annotate(m=TruncMonth("ticket__repair_record__completed_date"))
        .order_by()
        .values("m")
        .annotate(sell=Sum(line_total()), cost=Sum(line_cost()))
    )

    def key(m):
        m = m.date() if hasattr(m, "date") else m
        return (m.year, m.month)

    labor = {key(r["m"]): r["total"] or ZERO for r in labor_rows}
    parts = {key(r["m"]): (r["sell"] or ZERO, r["cost"] or ZERO) for r in parts_rows}
    months = []
    for i in range(6):
        d = _shift_month(first, i)
        sell, cost = parts.get((d.year, d.month), (ZERO, ZERO))
        inc = labor.get((d.year, d.month), ZERO) + sell
        months.append({"label": _month_label(d), "income": inc, "expense": cost, "profit": inc - cost})
    peak = max([m["income"] for m in months] + [m["expense"] for m in months] + [ZERO])
    for m in months:
        m["income_w"] = _pct(m["income"], peak)
        m["expense_w"] = _pct(m["expense"], peak)
    return months


@manager_required
def ledger(request):
    in_period, rows, f = _filtered(request)
    totals = _totals(in_period)

    today_first = timezone.localdate().replace(day=1)
    anchor = f["start"] or today_first
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    params = request.GET.copy()
    params.pop("page", None)

    return render(
        request,
        "accounting/ledger.html",
        {
            "f": f,
            "totals": totals,
            "income_breakdown": _income_breakdown(totals),
            "expense_breakdown": _expense_breakdown(in_period, totals["expense"]),
            "trend": _trend(anchor),
            "page": page,
            "qs": params.urlencode(),
            "prev_month": _shift_month(anchor, -1).strftime("%Y-%m") if f["start"] else None,
            "next_month": _shift_month(anchor, 1).strftime("%Y-%m")
            if f["start"] and _shift_month(anchor, 1) <= today_first
            else None,
            "this_month": today_first.strftime("%Y-%m"),
            "export_qs": request.GET.urlencode(),
        },
    )


def _safe_cell(text):
    """กัน CSV injection: ข้อความที่ขึ้นต้นด้วย = + - @ จะถูกตีความเป็นสูตรใน Excel"""
    text = text or ""
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


@manager_required
def export_csv(request):
    _, rows, f = _filtered(request)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="repair-accounting-{f["key"]}.csv"'
    response.write("\ufeff")  # BOM ให้ Excel อ่านภาษาไทยถูก
    w = csv.writer(response)
    w.writerow([
        "วันที่", "รหัสงานซ่อม", "ลูกค้า", "รุ่นมือถือ", "อะไหล่ที่ใช้",
        "ค่าแรง", "ค่าอะไหล่", "รายรับรวม", "รายจ่าย (ต้นทุนอะไหล่)", "กำไร", "หมายเหตุ",
    ])
    for r in rows:
        parts = "; ".join(f"{u.part.name} x{u.quantity}" for u in r.ticket.parts_used.all())
        w.writerow([
            r.completed_date.isoformat(),
            r.ticket.ticket_code,
            _safe_cell(r.ticket.customer_name),
            _safe_cell(r.ticket.device_model),
            _safe_cell(parts),
            r.labor_fee,
            r.parts_amount,
            r.income_amount,
            r.parts_cost,
            r.profit_amount,
            _safe_cell(r.note),
        ])
    return response


def _parts_box(ticket):
    """อะไหล่ที่ใช้ในงาน (โชว์ในหน้าฟอร์ม) พร้อมรายรับ/ต้นทุนรวม"""
    parts = list(ticket.parts_used.select_related("part"))
    return {
        "parts": parts,
        "parts_income": sum((u.total for u in parts), ZERO),
        "parts_cost": sum((u.cost_total for u in parts), ZERO),
    }


@manager_required
def record_create(request):
    """ปุ่ม "บันทึกรายรับ": เลือกงานซ่อมที่เสร็จสิ้น + กรอกค่าแรง (ลิงก์จากหน้างานจะเลือกงานให้ล่วงหน้า)"""
    initial = {}
    code = request.GET.get("ticket", "").strip()
    if code:
        ticket = RepairTicket.objects.filter(ticket_code__iexact=code).first()
        if ticket:
            initial["ticket"] = ticket.pk
    form = RepairRecordForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        rec = form.save(commit=False)
        rec.created_by = request.user
        rec.save()
        messages.success(request, f"บันทึกรายรับงาน {rec.ticket.ticket_code} เรียบร้อย")
        return redirect("accounting:ledger")
    chosen = form["ticket"].value()
    ticket = RepairTicket.objects.filter(pk=chosen).first() if str(chosen or "").isdigit() else None
    ctx = {"form": form, "title": "บันทึกรายรับ", "ticket": ticket}
    if ticket:
        ctx.update(_parts_box(ticket))
    return render(request, "accounting/record_form.html", ctx)


@manager_required
def record_edit(request, pk):
    record = get_object_or_404(RepairRecord.objects.completed().select_related("ticket"), pk=pk)
    form = RepairRecordForm(request.POST or None, instance=record, editing=True)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"บันทึกการแก้ไขงาน {record.ticket.ticket_code} เรียบร้อย")
        return redirect("accounting:ledger")
    ctx = {"form": form, "title": "แก้ไขรายรับ", "ticket": record.ticket, "record": record}
    ctx.update(_parts_box(record.ticket))
    return render(request, "accounting/record_form.html", ctx)


@manager_required
@require_POST
def record_delete(request, pk):
    """ยกเลิกการบันทึกรายรับ (ไม่กระทบงานซ่อมและสต็อก)"""
    record = get_object_or_404(RepairRecord, pk=pk)
    code = record.ticket.ticket_code
    record.delete()
    messages.success(request, f"ยกเลิกการบันทึกรายรับงาน {code} แล้ว")
    return redirect("accounting:ledger")
