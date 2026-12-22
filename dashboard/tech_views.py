"""หน้าของช่าง (เจ้าของร้าน/ผู้ดูแลก็เปิดดูรายละเอียดงานได้เช่นกัน)"""
from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.decorators import role_required
from inventory.forms import AddPartForm
from repairs.forms import StaffTicketForm, StatusUpdateForm
from repairs.models import Notification, RepairTicket
from repairs.services import (
    MANAGER_ROLES,
    STAFF_ROLES,
    Role,
    announce_new_ticket,
    assignable_technicians,
    can_work_on,
    change_status,
    get_ticket_for,
    record_status_change,
)

staff_required = role_required(*STAFF_ROLES, login_url="accounts:tech_login")


@staff_required
def dashboard(request):
    q = request.GET.get("q", "").strip()
    current = request.GET.get("status", "")
    is_manager = request.user.role in MANAGER_ROLES
    base = RepairTicket.objects.select_related("technician")
    if not is_manager:
        base = base.filter(technician=request.user)  # ช่างเห็นเฉพาะงานที่ได้รับมอบหมาย
    if q:
        base = base.filter(
            Q(customer_name__icontains=q)
            | Q(customer_phone__icontains=q)
            | Q(device_model__icontains=q)
            | Q(ticket_code__icontains=q)
        )
    counts = dict(base.order_by().values_list("status").annotate(n=Count("id")))
    stats = [
        {"value": s.value, "label": s.label, "count": counts.get(s.value, 0)}
        for s in RepairTicket.Status
    ]
    tickets = base
    if current in RepairTicket.Status.values:
        tickets = base.filter(status=current)
    else:
        current = ""
    return render(
        request,
        "dashboard/tech_dashboard.html",
        {"tickets": tickets.prefetch_related("photos"), "stats": stats, "total": sum(counts.values()), "current": current, "q": q, "is_manager": is_manager},
    )


def _history(user, ticket):
    """ประวัติซ่อมอื่นของลูกค้าคนเดียวกัน (ช่างเห็นเฉพาะงานที่ตัวเองได้รับมอบหมาย)"""
    qs = RepairTicket.objects.filter(customer_phone=ticket.customer_phone).exclude(pk=ticket.pk)
    if user.role not in MANAGER_ROLES:
        qs = qs.filter(technician=user)
    return qs[:5]


@staff_required
def ticket_detail(request, pk):
    ticket = get_ticket_for(request.user, pk)
    is_manager = request.user.role in MANAGER_ROLES
    form = StatusUpdateForm(request.POST or None, initial={"status": ticket.status})
    ticket_parts = list(ticket.parts_used.select_related("part"))
    parts_total = sum(u.total for u in ticket_parts)
    parts_cost = sum(u.cost_total for u in ticket_parts)
    # บัญชีงานซ่อม (เฉพาะเจ้าของร้านเห็น)
    record = getattr(ticket, "repair_record", None) if request.user.role == Role.OWNER else None
    record_income = record.labor_fee + parts_total if record else None
    record_profit = record_income - parts_cost if record else None
    if request.method == "POST" and form.is_valid():
        changed = change_status(
            ticket, form.cleaned_data["status"], request.user, form.cleaned_data["note"]
        )
        if changed:
            messages.success(request, "บันทึกสถานะและแจ้งเจ้าของร้านเรียบร้อย")
        return redirect("tech:detail", pk=pk)
    return render(
        request,
        "dashboard/ticket_detail.html",
        {
            "ticket": ticket,
            "status_form": form,
            "logs": ticket.logs.select_related("changed_by")[:20],
            "ticket_parts": ticket_parts,
            "parts_total": parts_total,
            "parts_cost": parts_cost,
            "record": record,
            "record_income": record_income,
            "record_profit": record_profit,
            "parts_form": AddPartForm(),
            "history": _history(request.user, ticket),
            "is_manager": is_manager,
            "technicians": assignable_technicians() if is_manager else None,
        },
    )


@staff_required
def ticket_create(request):
    form = StaffTicketForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        ticket = form.save(commit=False)
        if request.user.role == Role.TECHNICIAN:
            ticket.technician = request.user  # ช่างเปิดงานเอง (ลูกค้าหน้าร้าน) = รับงานนั้นเอง
        ticket.save()
        announce_new_ticket(ticket, actor=request.user)
        messages.success(request, f"เพิ่มงานซ่อม {ticket.ticket_code} เรียบร้อย")
        return redirect("tech:detail", pk=ticket.pk)
    return render(request, "dashboard/ticket_form.html", {"form": form, "title": "เพิ่มงานซ่อมใหม่"})


@staff_required
def ticket_edit(request, pk):
    ticket = get_ticket_for(request.user, pk)
    old_status = ticket.status  # ต้องเก็บก่อน bind ฟอร์ม
    form = StaffTicketForm(request.POST or None, instance=ticket)
    if request.method == "POST" and form.is_valid():
        ticket = form.save()
        if ticket.status != old_status:
            record_status_change(ticket, old_status, ticket.status, request.user)
        messages.success(request, "บันทึกการแก้ไขเรียบร้อย")
        return redirect("tech:detail", pk=pk)
    return render(
        request,
        "dashboard/ticket_form.html",
        {"form": form, "title": f"แก้ไขงานซ่อม {ticket.ticket_code}", "ticket": ticket},
    )


@staff_required
@require_POST
def ticket_delete(request, pk):
    ticket = get_ticket_for(request.user, pk)
    code = ticket.ticket_code
    ticket.delete()
    messages.success(request, f"ลบงานซ่อม {code} แล้ว")
    return redirect("tech:dashboard")


@staff_required
def notifications(request):
    if request.method == "POST":
        Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
        return redirect("tech:notifications")
    items = Notification.objects.filter(recipient=request.user).select_related("ticket")[:100]
    return render(request, "dashboard/notifications.html", {"items": items})


@staff_required
def notification_open(request, pk):
    item = get_object_or_404(Notification, pk=pk, recipient=request.user)
    if not item.is_read:
        item.is_read = True
        item.save(update_fields=["is_read"])
    # ถ้าไม่มีสิทธิ์เปิดงานนั้นแล้ว (เช่น ถูกย้ายให้ช่างคนอื่น) พากลับหน้าแจ้งเตือนแทน 403
    if item.ticket_id and can_work_on(request.user, item.ticket):
        return redirect("tech:detail", pk=item.ticket_id)
    return redirect("tech:notifications")
