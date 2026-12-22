import django.db.models.deletion
import django.utils.timezone
from decimal import Decimal

from django.conf import settings
from django.db import migrations, models


def convert_old_income(apps, schema_editor):
    """แปลงรายรับค่าซ่อมเดิมที่ผูกรหัสงานซ่อม เป็นรายการบัญชีงานซ่อม

    - 1 งานซ่อม = 1 รายการ: ยอดที่เคยบันทึกรวมกัน - ค่าอะไหล่ของงานนั้น = ค่าแรง (ไม่ต่ำกว่า 0)
    - วันที่ใช้วันที่ของรายการรายรับล่าสุด
    - รายรับ/รายจ่ายอื่นที่ไม่ผูกกับงานซ่อม (เช่น ค่าเช่า ขายของ) ไม่ถูกย้ายมา
    """
    Transaction = apps.get_model("accounting", "Transaction")
    TicketPart = apps.get_model("inventory", "TicketPart")
    RepairRecord = apps.get_model("accounting", "RepairRecord")

    by_ticket = {}
    for t in Transaction.objects.filter(type="income", ticket__isnull=False).order_by("date", "id"):
        entry = by_ticket.setdefault(t.ticket_id, {"paid": Decimal("0"), "date": t.date, "by": t.created_by_id})
        entry["paid"] += t.amount
        entry["date"] = t.date
    for ticket_id, e in by_ticket.items():
        parts = sum(
            (p.quantity * p.unit_price for p in TicketPart.objects.filter(ticket_id=ticket_id)), Decimal("0")
        )
        RepairRecord.objects.get_or_create(
            ticket_id=ticket_id,
            defaults={
                "completed_date": e["date"],
                "labor_fee": max(e["paid"] - parts, Decimal("0")),
                "created_by_id": e["by"],
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ("accounting", "0001_initial"),
        ("repairs", "0004_repairticket_technician"),
        ("inventory", "0002_ticketpart_unit_cost"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RepairRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("completed_date", models.DateField(db_index=True, default=django.utils.timezone.localdate, verbose_name="วันที่รับเงิน/ซ่อมเสร็จ")),
                ("labor_fee", models.DecimalField(decimal_places=2, default=0, max_digits=10, verbose_name="ค่าแรง/ค่าบริการ (บาท)")),
                ("note", models.CharField(blank=True, max_length=200, verbose_name="หมายเหตุ")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("ticket", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="repair_record", to="repairs.repairticket")),
            ],
            options={"ordering": ["-completed_date", "-id"]},
        ),
        migrations.RunPython(convert_old_income, migrations.RunPython.noop),
    ]
