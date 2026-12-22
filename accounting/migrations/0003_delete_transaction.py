from django.db import migrations


class Migration(migrations.Migration):
    """เลิกบันทึกรายรับ-รายจ่ายทั่วไป เหลือเฉพาะบัญชีงานซ่อม"""

    dependencies = [
        ("accounting", "0002_repairrecord"),
    ]

    operations = [
        migrations.DeleteModel(name="Transaction"),
    ]
