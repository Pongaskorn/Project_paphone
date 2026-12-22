from django import forms

from repairs.forms import INPUT
from repairs.models import RepairTicket

from .models import RepairRecord


class RepairRecordForm(forms.ModelForm):
    """บันทึกรายรับของงานซ่อมที่เสร็จสิ้น (ค่าอะไหล่/ต้นทุนมาจากสต็อกอัตโนมัติ)"""

    ticket = forms.ModelChoiceField(
        label="งานซ่อมที่เสร็จสิ้น",
        queryset=RepairTicket.objects.none(),
        empty_label="-- เลือกงานซ่อม --",
        widget=forms.Select(attrs={"class": INPUT}),
    )

    class Meta:
        model = RepairRecord
        fields = ["ticket", "labor_fee", "completed_date", "note"]
        widgets = {
            "labor_fee": forms.NumberInput(attrs={"class": INPUT, "step": "0.01", "min": "0"}),
            "completed_date": forms.DateInput(attrs={"class": INPUT, "type": "date"}, format="%Y-%m-%d"),
            "note": forms.TextInput(attrs={"class": INPUT, "placeholder": "เช่น ลูกค้าจ่ายเงินสด, ซ่อมประกัน"}),
        }

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["labor_fee"].help_text = "ใส่ 0 ถ้าไม่คิดค่าแรง"
        if editing:
            del self.fields["ticket"]  # เปลี่ยนงานของรายการไม่ได้
        else:
            # เลือกได้เฉพาะงานที่เสร็จสิ้นและยังไม่เคยบันทึกรายรับ
            self.fields["ticket"].queryset = RepairTicket.objects.filter(
                status=RepairTicket.Status.COMPLETED, repair_record__isnull=True
            ).order_by("-updated_at")
            self.fields["ticket"].label_from_instance = (
                lambda t: f"{t.ticket_code} · {t.device_model} · {t.customer_name}"
            )

    def clean_labor_fee(self):
        fee = self.cleaned_data["labor_fee"]
        if fee < 0:
            raise forms.ValidationError("ค่าแรงต้องไม่ติดลบ")
        return fee
