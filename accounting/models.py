from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import DecimalField, ExpressionWrapper, F, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

MONEY = DecimalField(max_digits=12, decimal_places=2)
ZERO = Decimal("0.00")


def line_total():
    """รายรับจากอะไหล่ 1 แถว = จำนวน × ราคาที่คิดลูกค้า (ราคา ณ ตอนที่ใช้)"""
    return ExpressionWrapper(F("quantity") * F("unit_price"), output_field=MONEY)


def line_cost():
    """รายจ่าย (ต้นทุนอะไหล่) 1 แถว = จำนวน × ต้นทุนต่อชิ้น (ต้นทุน ณ ตอนที่ใช้)"""
    return ExpressionWrapper(F("quantity") * F("unit_cost"), output_field=MONEY)


def _parts_sum(expr):
    from inventory.models import TicketPart

    sub = (
        TicketPart.objects.filter(ticket_id=OuterRef("ticket_id"))
        .order_by()
        .values("ticket_id")
        .annotate(s=Sum(expr))
        .values("s")
    )
    return Coalesce(Subquery(sub, output_field=MONEY), Value(ZERO, output_field=MONEY))


class RepairRecordQuerySet(models.QuerySet):
    def completed(self):
        """นับเฉพาะงานที่สถานะ "เสร็จสิ้น" อยู่ตอนนี้
        (ถ้าเปิดงานกลับมาซ่อมต่อ รายการจะไม่ถูกนับ แต่รายการที่บันทึกไว้ไม่หาย)"""
        return self.filter(ticket__status="completed")

    def with_totals(self):
        """เติมยอดของแต่ละงาน
        parts_amount  = ค่าอะไหล่ที่คิดลูกค้า (รายรับ)
        income_amount = ค่าบริการ + ค่าอะไหล่ (รายรับรวม)
        parts_cost    = ต้นทุนอะไหล่ (รายจ่าย)
        profit_amount = รายรับรวม - ต้นทุนอะไหล่
        """
        return (
            self.annotate(parts_amount=_parts_sum(line_total()), parts_cost=_parts_sum(line_cost()))
            .annotate(income_amount=ExpressionWrapper(F("labor_fee") + F("parts_amount"), output_field=MONEY))
            .annotate(profit_amount=ExpressionWrapper(F("income_amount") - F("parts_cost"), output_field=MONEY))
        )


class RepairRecord(models.Model):
    """บัญชีงานซ่อม: 1 งานซ่อมที่เสร็จสิ้นและเจ้าของร้านกด "บันทึกรายรับ" แล้ว = 1 รายการ

    - รายรับ  = ค่าแรง (กรอกเอง) + ค่าอะไหล่ที่คิดลูกค้า (ดึงจากอะไหล่ที่ใช้ในงาน)
    - รายจ่าย = ต้นทุนอะไหล่ที่ใช้ในงานนั้น (ดึงจากสต็อกอัตโนมัติ) ไม่มีการบันทึกรายจ่ายเอง
    - กำไร    = รายรับ - รายจ่าย
    """

    ticket = models.OneToOneField(
        "repairs.RepairTicket", on_delete=models.CASCADE, related_name="repair_record"
    )
    completed_date = models.DateField("วันที่รับเงิน/ซ่อมเสร็จ", default=timezone.localdate, db_index=True)
    labor_fee = models.DecimalField("ค่าบริการ (บาท)", max_digits=10, decimal_places=2, default=0)
    note = models.CharField("หมายเหตุ", max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = RepairRecordQuerySet.as_manager()

    class Meta:
        ordering = ["-completed_date", "-id"]

    def __str__(self):
        return f"{self.completed_date} {self.ticket_id}"
