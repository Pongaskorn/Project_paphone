from django.db import migrations, models


def backfill_unit_cost(apps, schema_editor):
    """งานเก่าที่ใช้อะไหล่ไปแล้ว ใช้ราคาทุนปัจจุบันของอะไหล่เป็นต้นทุนโดยประมาณ"""
    TicketPart = apps.get_model("inventory", "TicketPart")
    for usage in TicketPart.objects.select_related("part"):
        usage.unit_cost = usage.part.cost_price
        usage.save(update_fields=["unit_cost"])


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="ticketpart",
            name="unit_cost",
            field=models.DecimalField(decimal_places=2, default=0, max_digits=8, verbose_name="ต้นทุนต่อชิ้น (ตอนใช้)"),
        ),
        migrations.RunPython(backfill_unit_cost, migrations.RunPython.noop),
    ]
