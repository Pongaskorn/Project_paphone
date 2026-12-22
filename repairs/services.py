"""ตรรกะที่หลาย view ใช้ร่วมกัน: เปลี่ยนสถานะ + บันทึก log + ส่งแจ้งเตือน"""
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404

from accounts.models import User

from .models import Notification, RepairTicket, StatusLog

Role = User.Role
STAFF_ROLES = (Role.TECHNICIAN, Role.OWNER, Role.ADMIN)
MANAGER_ROLES = (Role.OWNER, Role.ADMIN)


def notify(roles, ticket, message, exclude=None):
    recipients = get_user_model().objects.filter(role__in=roles, is_active=True)
    if exclude is not None:
        recipients = recipients.exclude(pk=exclude.pk)
    Notification.objects.bulk_create(
        [Notification(recipient=u, ticket=ticket, message=message[:255]) for u in recipients]
    )


def notify_users(users, ticket, message):
    Notification.objects.bulk_create(
        [Notification(recipient=u, ticket=ticket, message=message[:255]) for u in users]
    )


# ---------- สิทธิ์การทำงานกับงานซ่อมแต่ละงาน ----------
def can_work_on(user, ticket):
    """เจ้าของร้าน/ผู้ดูแลทำได้ทุกงาน ช่างทำได้เฉพาะงานที่ได้รับมอบหมาย"""
    if user.role in MANAGER_ROLES:
        return True
    return user.role == Role.TECHNICIAN and ticket.technician_id == user.pk


def get_ticket_for(user, pk):
    """ดึงงานซ่อม ถ้าไม่มีสิทธิ์ทำงานนี้ -> 403"""
    ticket = get_object_or_404(RepairTicket, pk=pk)
    if not can_work_on(user, ticket):
        raise PermissionDenied
    return ticket


# ---------- การมอบหมายงานให้ช่าง ----------
class AssignmentError(Exception):
    """มอบหมายไม่ได้ (เช่น เลือกคนที่ไม่ใช่ช่าง) ข้อความใช้แสดงผู้ใช้ได้เลย"""


def assignable_technicians():
    """ช่างที่เปิดใช้งาน พร้อมจำนวนงานค้าง (ยังไม่เสร็จ) เพื่อช่วยตัดสินใจแบ่งงาน"""
    return (
        get_user_model()
        .objects.filter(role=Role.TECHNICIAN, is_active=True)
        .annotate(
            open_jobs=Count(
                "assigned_tickets",
                filter=Q(assigned_tickets__status__in=[s for s in RepairTicket.Status.values if s != RepairTicket.Status.COMPLETED]),
            )
        )
        .order_by("first_name", "username")
    )


@transaction.atomic
def assign_ticket(ticket, technician, actor):
    """มอบหมาย/ย้าย/ยกเลิกช่างของงานซ่อม (technician=None คือยกเลิก)
    บันทึกลงประวัติของงาน และแจ้งเตือนช่างที่เกี่ยวข้อง + ผู้จัดการคนอื่น"""
    if technician is not None and (technician.role != Role.TECHNICIAN or not technician.is_active):
        raise AssignmentError("ผู้ที่เลือกไม่ใช่ช่างที่เปิดใช้งานอยู่")
    previous = ticket.technician
    if (previous is None and technician is None) or (
        previous is not None and technician is not None and previous.pk == technician.pk
    ):
        return False

    ticket.technician = technician
    ticket.save(update_fields=["technician", "updated_at"])

    if technician is not None:
        note = f"มอบหมายงานให้ {technician}" + (f" (ย้ายจาก {previous})" if previous else "")
    else:
        note = f"ยกเลิกการมอบหมาย (เดิม: {previous})"
    StatusLog.objects.create(
        ticket=ticket, old_status=ticket.status, new_status=ticket.status, changed_by=actor, note=note
    )

    label = f"{ticket.ticket_code}: {ticket.device_model}"
    if technician is not None:
        notify_users([technician], ticket, f"คุณได้รับมอบหมายงาน {label} ({ticket.customer_name})")
    if previous is not None:
        moved = f"ย้ายไปให้ {technician}" if technician is not None else "ถูกยกเลิกการมอบหมาย"
        notify_users([previous], ticket, f"งาน {label} {moved}")
    notify(MANAGER_ROLES, ticket, f"{actor}: {note} ({ticket.ticket_code})", exclude=actor)
    return True


def announce_new_ticket(ticket, actor=None):
    """แจ้งเตือนเมื่อมีงานซ่อมใหม่"""
    if actor is None or actor.role == Role.USER:
        # ลูกค้าแจ้งซ่อม -> เจ้าของร้าน/ผู้ดูแลเป็นผู้มอบหมายช่าง (ช่างยังไม่เห็นงานจนกว่าจะถูกมอบหมาย)
        notify(
            MANAGER_ROLES,
            ticket,
            f"มีงานซ่อมใหม่ {ticket.ticket_code}: {ticket.device_model} ({ticket.customer_name}) รอมอบหมายช่าง",
        )
    else:
        notify(MANAGER_ROLES, ticket, f"{actor} เพิ่มงานซ่อมใหม่ {ticket.ticket_code}", exclude=actor)


def record_status_change(ticket, old_status, new_status, actor, note=""):
    StatusLog.objects.create(
        ticket=ticket, old_status=old_status, new_status=new_status, changed_by=actor, note=note
    )
    # ช่างรายงานสถานะ -> แจ้งเจ้าของร้าน/ผู้ดูแล
    if actor is not None and actor.role == Role.TECHNICIAN:
        label = RepairTicket.Status(new_status).label
        text = f"ช่าง {actor} แจ้งสถานะงาน {ticket.ticket_code}: {label}"
        if note:
            text += f" ({note})"
        notify(MANAGER_ROLES, ticket, text, exclude=actor)


@transaction.atomic
def change_status(ticket, new_status, actor, note=""):
    """เปลี่ยนสถานะ (หรือบันทึกรายงานเฉพาะหมายเหตุ) พร้อม log และแจ้งเตือน"""
    old = ticket.status
    if new_status == old and not note:
        return False
    ticket.status = new_status
    ticket.save(update_fields=["status", "updated_at"])
    record_status_change(ticket, old, new_status, actor, note)
    return True
