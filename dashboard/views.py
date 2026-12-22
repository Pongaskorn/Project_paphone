from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from accounts.decorators import role_required
from repairs.models import RepairTicket
from repairs.services import AssignmentError, Role, assign_ticket, assignable_technicians, change_status

# หน้าจัดการของเจ้าของร้าน / ผู้ดูแลระบบ
manager_required = role_required("owner", "admin", login_url="accounts:admin_login")


def _back(request):
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect("dashboard:manage")


@manager_required
def manage(request):
    current = request.GET.get("status", "")
    tech_filter = request.GET.get("tech", "")  # "" = ทั้งหมด, "none" = ยังไม่มอบหมาย, เลข id = ช่างคนนั้น
    base = RepairTicket.objects.select_related("technician").prefetch_related("photos")
    if tech_filter == "none":
        base = base.filter(technician__isnull=True)
    elif tech_filter.isdigit():
        base = base.filter(technician_id=int(tech_filter))
    else:
        tech_filter = ""
    tickets = base
    if current in RepairTicket.Status.values:
        tickets = tickets.filter(status=current)
    else:
        current = ""
    counts = dict(base.order_by().values_list("status").annotate(n=Count("id")))
    stats = [
        {"value": s.value, "label": s.label, "count": counts.get(s.value, 0)}
        for s in RepairTicket.Status
    ]
    return render(
        request,
        "dashboard/manage.html",
        {
            "tickets": tickets,
            "stats": stats,
            "total": sum(counts.values()),
            "current": current,
            "tech_filter": tech_filter,
            "technicians": list(assignable_technicians()),
            "status_choices": RepairTicket.Status.choices,
        },
    )


@manager_required
@require_POST
def update_status(request, pk):
    ticket = get_object_or_404(RepairTicket, pk=pk)
    new_status = request.POST.get("status")
    if new_status in RepairTicket.Status.values:
        change_status(ticket, new_status, request.user)
    return _back(request)


@manager_required
@require_POST
def delete_ticket(request, pk):
    get_object_or_404(RepairTicket, pk=pk).delete()
    return _back(request)


@manager_required
@require_POST
def assign_technician(request, pk):
    """เจ้าของร้าน/ผู้ดูแลเลือกช่างให้งานซ่อม (ค่าว่าง = ยกเลิกการมอบหมาย)"""
    ticket = get_object_or_404(RepairTicket, pk=pk)
    raw = request.POST.get("technician", "")
    technician = None
    if raw:
        technician = (
            get_user_model().objects.filter(pk=int(raw), role=Role.TECHNICIAN, is_active=True).first()
            if raw.isdigit()
            else None
        )
        if technician is None:
            messages.error(request, "ไม่พบช่างที่เลือก")
            return _back(request)
    try:
        changed = assign_ticket(ticket, technician, request.user)
    except AssignmentError as e:
        messages.error(request, str(e))
        return _back(request)
    if changed:
        if technician is not None:
            messages.success(request, f"มอบหมายงาน {ticket.ticket_code} ให้ {technician} แล้ว")
        else:
            messages.success(request, f"ยกเลิกการมอบหมายงาน {ticket.ticket_code} แล้ว")
    return _back(request)
