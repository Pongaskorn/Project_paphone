from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts.models import User
from inventory.models import Part, TicketPart
from inventory.services import receive_stock, remove_part, use_part
from repairs.models import RepairTicket
from repairs.services import change_status

from .models import RepairRecord


def new_ticket(**kw):
    data = dict(customer_name="a", customer_phone="0812345678", device_model="iPhone 13", symptom="y")
    data.update(kw)
    return RepairTicket.objects.create(**data)


class Base(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", password="x", role="owner")
        self.admin = User.objects.create_user("adm", password="x", role="admin")
        self.tech = User.objects.create_user("tech", password="x", role="technician")
        self.member = User.objects.create_user("mem", password="x", role="user")
        # ขาย 200 ทุน 120
        self.part = Part.objects.create(sku="P1", name="จอ", category="screen", cost_price=120, sell_price=200, min_quantity=1)
        receive_stock(self.part, 10, self.owner, "ยอดยกมา")
        self.ticket = new_ticket(technician=self.tech)

    def done(self, ticket=None):
        ticket = ticket or self.ticket
        change_status(ticket, "completed", self.tech)
        return ticket

    def record(self, labor="0", parts_qty=0, ticket=None, day=None, **kw):
        """ช่างใช้อะไหล่ -> งานเสร็จ -> เจ้าของร้านบันทึกรายรับ"""
        t = ticket or new_ticket(technician=self.tech)
        if parts_qty:
            use_part(t, self.part, parts_qty, self.tech)
        self.done(t)
        return RepairRecord.objects.create(
            ticket=t, labor_fee=Decimal(labor), completed_date=day or timezone.localdate(), created_by=self.owner, **kw
        )

    def row(self, rec):
        return RepairRecord.objects.with_totals().get(pk=rec.pk)


class NoManualExpenseTests(Base):
    def test_ledger_has_no_income_button(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("accounting:ledger"))
        self.assertNotContains(r, "+ บันทึกรายรับ")
        self.assertNotContains(r, reverse("accounting:create"))
        self.assertNotContains(r, "บันทึกรายจ่าย")
        with self.assertRaises(NoReverseMatch):
            reverse("accounting:create", args=["expense"])

    def test_not_recorded_until_button_pressed(self):
        self.done()
        self.assertEqual(RepairRecord.objects.count(), 0)

    def test_receiving_stock_creates_no_accounting_entry(self):
        self.client.force_login(self.owner)
        r = self.client.post(
            reverse("inventory:receive", args=[self.part.pk]), {"quantity": 3, "cost_price": "130", "record_expense": "on"}
        )
        self.assertEqual(r.status_code, 302)
        self.part.refresh_from_db()
        self.assertEqual((self.part.quantity, self.part.cost_price), (13, Decimal("130")))
        self.assertEqual(RepairRecord.objects.count(), 0)


class StockLinkTests(Base):
    def test_income_expense_profit_from_stock_usage(self):
        rec = self.record(labor="150", parts_qty=2)  # รายรับ 150+400 รายจ่าย 240
        r = self.row(rec)
        self.assertEqual((r.parts_amount, r.parts_cost), (Decimal("400"), Decimal("240")))
        self.assertEqual((r.income_amount, r.profit_amount), (Decimal("550"), Decimal("310")))

    def test_repair_without_parts_has_no_expense(self):
        r = self.row(self.record(labor="250"))
        self.assertEqual((r.income_amount, r.parts_cost, r.profit_amount), (Decimal("250"), Decimal("0"), Decimal("250")))

    def test_unit_cost_snapshot_survives_later_cost_change(self):
        rec = self.record(labor="0", parts_qty=1)
        self.part.cost_price = Decimal("999")
        self.part.sell_price = Decimal("999")
        self.part.save()
        r = self.row(rec)
        self.assertEqual((r.parts_amount, r.parts_cost), (Decimal("200"), Decimal("120")))
        self.assertEqual(TicketPart.objects.get().unit_cost, Decimal("120"))

    def test_changing_parts_after_recording_updates_amounts_and_stock(self):
        t = new_ticket(technician=self.tech)
        use_part(t, self.part, 1, self.tech)
        rec = self.record(labor="100", ticket=t)
        use_part(t, self.part, 2, self.tech)
        r = self.row(rec)
        self.assertEqual((r.parts_amount, r.parts_cost), (Decimal("600"), Decimal("360")))
        remove_part(TicketPart.objects.get(ticket=t), self.tech)
        r = self.row(rec)
        self.assertEqual((r.parts_amount, r.parts_cost, r.profit_amount), (Decimal("0"), Decimal("0"), Decimal("100")))
        self.part.refresh_from_db()
        self.assertEqual(self.part.quantity, 10)

    def test_delete_ticket_removes_record_and_returns_stock(self):
        rec = self.record(labor="100", parts_qty=2)
        rec.ticket.delete()
        self.assertEqual(RepairRecord.objects.count(), 0)
        self.part.refresh_from_db()
        self.assertEqual(self.part.quantity, 10)


class RecordIncomeTests(Base):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.url = reverse("accounting:create")

    def test_create_links_completed_ticket(self):
        use_part(self.ticket, self.part, 1, self.tech)
        self.done()
        r = self.client.post(
            self.url,
            {"ticket": self.ticket.pk, "labor_fee": "300", "completed_date": timezone.localdate().isoformat(), "note": "เงินสด"},
        )
        self.assertRedirects(r, reverse("accounting:ledger"))
        rec = RepairRecord.objects.get()
        self.assertEqual((rec.ticket, rec.labor_fee, rec.created_by), (self.ticket, Decimal("300"), self.owner))

    def test_only_completed_unrecorded_tickets_selectable(self):
        other = new_ticket(technician=self.tech)  # ยังไม่เสร็จ
        done_ok = self.done(new_ticket(technician=self.tech))
        done_recorded = self.record()
        qs = self.client.get(self.url).context["form"].fields["ticket"].queryset
        self.assertEqual(list(qs), [done_ok])
        self.assertNotIn(other, qs)
        self.assertNotIn(done_recorded.ticket, qs)
        # ส่งงานที่ไม่เข้าเงื่อนไขมาตรงๆ ต้องไม่ผ่าน
        bad = {"labor_fee": "10", "completed_date": "2026-01-01"}
        for t in (other, done_recorded.ticket):
            self.assertEqual(self.client.post(self.url, {**bad, "ticket": t.pk}).status_code, 200)
        self.assertEqual(RepairRecord.objects.count(), 1)

    def test_prefill_from_ticket_page_and_shows_parts(self):
        use_part(self.ticket, self.part, 2, self.tech)
        self.done()
        r = self.client.get(self.url, {"ticket": self.ticket.ticket_code.lower()})
        self.assertEqual(r.context["form"].initial["ticket"], self.ticket.pk)
        self.assertEqual((r.context["parts_income"], r.context["parts_cost"]), (Decimal("400"), Decimal("240")))

    def test_labor_validation(self):
        self.done()
        base = {"ticket": self.ticket.pk, "completed_date": "2026-03-01"}
        for bad in ("", "-5", "abc"):
            self.assertEqual(self.client.post(self.url, {**base, "labor_fee": bad}).status_code, 200, bad)
        self.assertEqual(RepairRecord.objects.count(), 0)
        self.assertEqual(self.client.post(self.url, {**base, "labor_fee": "0"}).status_code, 302)  # ไม่คิดค่าแรง

    def test_edit_labor_but_not_ticket_or_parts(self):
        rec = self.record(labor="100", parts_qty=1)
        other = self.done(new_ticket(technician=self.tech))
        url = reverse("accounting:edit", args=[rec.pk])
        self.assertNotIn("ticket", self.client.get(url).context["form"].fields)
        self.client.post(url, {"labor_fee": "250", "completed_date": "2026-03-01", "ticket": other.pk, "parts_amount": "1"})
        rec.refresh_from_db()
        self.assertEqual((rec.labor_fee, str(rec.completed_date)), (Decimal("250"), "2026-03-01"))
        self.assertNotEqual(rec.ticket, other)
        self.assertEqual(self.row(rec).parts_amount, Decimal("200"))

    def test_delete_unrecords_only(self):
        rec = self.record(labor="100", parts_qty=1)
        self.assertEqual(self.client.get(reverse("accounting:delete", args=[rec.pk])).status_code, 405)
        self.client.post(reverse("accounting:delete", args=[rec.pk]))
        self.assertEqual(RepairRecord.objects.count(), 0)
        rec.ticket.refresh_from_db()
        self.assertEqual(rec.ticket.status, "completed")  # งานซ่อมไม่เปลี่ยน
        self.part.refresh_from_db()
        self.assertEqual(self.part.quantity, 9)  # สต็อกไม่เปลี่ยน

    def test_reopened_ticket_not_counted_or_editable(self):
        rec = self.record(labor="500")
        change_status(rec.ticket, "repairing", self.owner)
        t = self.client.get(reverse("accounting:ledger")).context["totals"]
        self.assertEqual((t["jobs"], t["income"]), (0, Decimal("0")))
        self.assertEqual(self.client.get(reverse("accounting:edit", args=[rec.pk])).status_code, 404)
        self.done(rec.ticket)  # เสร็จอีกครั้ง -> กลับมานับ ค่าแรงเดิมยังอยู่
        t = self.client.get(reverse("accounting:ledger")).context["totals"]
        self.assertEqual(t["income"], Decimal("500"))


class LedgerTests(Base):
    def test_only_owner_can_access(self):
        rec = self.record(labor="100")
        gets = [reverse("accounting:ledger"), reverse("accounting:export"), reverse("accounting:create"),
                reverse("accounting:edit", args=[rec.pk])]
        delete = reverse("accounting:delete", args=[rec.pk])
        for url in gets:
            self.assertEqual(self.client.get(url).status_code, 302)
        for user in (self.admin, self.tech, self.member):
            self.client.force_login(user)
            for url in gets:
                self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(delete).status_code, 403)
            self.assertEqual(self.client.post(reverse("accounting:create"), {}).status_code, 403)
        self.assertEqual(RepairRecord.objects.count(), 1)
        self.client.force_login(self.owner)
        for url in gets:
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_nav_link_for_owner_only_and_not_in_django_admin(self):
        from django.contrib import admin as dj_admin

        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(reverse("tech:dashboard")), reverse("accounting:ledger"))
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(reverse("tech:dashboard")), reverse("accounting:ledger"))
        self.assertNotIn(RepairRecord, dj_admin.site._registry)

    def test_income_expense_profit_totals_for_selected_month(self):
        last_month_day = timezone.localdate().replace(day=1) - timedelta(days=1)
        self.record(labor="300", parts_qty=1)  # รายรับ 500 รายจ่าย 120
        self.record(labor="100")  # รายรับ 100
        self.record(labor="9999", day=last_month_day)
        self.client.force_login(self.owner)
        url = reverse("accounting:ledger")

        t = self.client.get(url).context["totals"]
        self.assertEqual((t["jobs"], t["income"], t["expense"], t["profit"]), (2, Decimal("600"), Decimal("120"), Decimal("480")))
        t = self.client.get(url, {"month": last_month_day.strftime("%Y-%m")}).context["totals"]
        self.assertEqual((t["income"], t["expense"], t["profit"]), (Decimal("9999"), Decimal("0"), Decimal("9999")))
        t = self.client.get(url, {"month": "all"}).context["totals"]
        self.assertEqual((t["jobs"], t["income"], t["expense"]), (3, Decimal("10599"), Decimal("120")))

    def test_loss_when_cost_exceeds_income(self):
        self.record(labor="0", parts_qty=1)
        self.part.sell_price = Decimal("50")
        self.part.save()
        rec2 = self.record(labor="0")
        use_part(rec2.ticket, self.part, 1, self.tech)  # ขาย 50 ทุน 120 -> ขาดทุน 70
        self.client.force_login(self.owner)
        t = self.client.get(reverse("accounting:ledger")).context["totals"]
        self.assertEqual((t["income"], t["expense"], t["profit"]), (Decimal("250"), Decimal("240"), Decimal("10")))
        self.assertEqual(self.row(rec2).profit_amount, Decimal("-70"))

    def test_breakdowns(self):
        self.record(labor="300", parts_qty=2)
        self.client.force_login(self.owner)
        ctx = self.client.get(reverse("accounting:ledger")).context
        self.assertEqual({r["label"]: r["total"] for r in ctx["income_breakdown"]}, {"ค่าแรง/ค่าบริการ": Decimal("300"), "ค่าอะไหล่": Decimal("400")})
        self.assertEqual([(r["label"], r["total"]) for r in ctx["expense_breakdown"]], [("หน้าจอ", Decimal("240"))])

    def test_search(self):
        a = self.record(labor="100", ticket=new_ticket(technician=self.tech, customer_name="สมชาย", device_model="Galaxy S24"))
        self.record(labor="200", ticket=new_ticket(technician=self.tech, customer_name="สมหญิง", device_model="iPhone 15"))
        self.client.force_login(self.owner)
        for q in ("สมชาย", "S24", a.ticket.ticket_code.lower()):
            rows = list(self.client.get(reverse("accounting:ledger"), {"q": q}).context["page"])
            self.assertEqual([r.pk for r in rows], [a.pk], q)

    def test_bad_and_extreme_month_do_not_crash(self):
        self.client.force_login(self.owner)
        for m in ("zzz", "2026-13", "", "9999-12", "0001-01", "1999-12"):
            self.assertEqual(self.client.get(reverse("accounting:ledger"), {"month": m}).status_code, 200)

    def test_trend_six_months(self):
        self.record(labor="300", parts_qty=1)
        self.client.force_login(self.owner)
        trend = self.client.get(reverse("accounting:ledger")).context["trend"]
        self.assertEqual(len(trend), 6)
        cur = trend[-1]
        self.assertEqual((cur["income"], cur["expense"], cur["profit"]), (Decimal("500"), Decimal("120"), Decimal("380")))

    def test_csv_export(self):
        self.record(labor="300", parts_qty=1, note="=HYPERLINK(1)")
        self.client.force_login(self.owner)
        r = self.client.get(reverse("accounting:export"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/csv", r["Content-Type"])
        body = r.content.decode("utf-8")
        self.assertTrue(body.startswith("\ufeff"))
        for expected in ("จอ x1", "500.00", "120.00", "380.00", "'=HYPERLINK(1)"):
            self.assertIn(expected, body)


class TicketPageTests(Base):
    def test_finance_card_states_and_owner_only(self):
        url = reverse("tech:detail", args=[self.ticket.pk])
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(url), "เมื่อสถานะงานเป็น")  # ยังไม่เสร็จ

        use_part(self.ticket, self.part, 1, self.tech)
        self.done()
        r = self.client.get(url)
        self.assertContains(r, "บันทึกรายรับงานนี้")
        self.assertContains(r, reverse("accounting:create") + "?ticket=" + self.ticket.ticket_code)

        RepairRecord.objects.create(ticket=self.ticket, labor_fee=Decimal("100"), created_by=self.owner)
        r = self.client.get(url)
        self.assertEqual((r.context["record_income"], r.context["parts_cost"], r.context["record_profit"]),
                         (Decimal("300"), Decimal("120"), Decimal("180")))
        for user in (self.tech, self.admin):
            self.client.force_login(user)
            self.assertNotContains(self.client.get(url), "บัญชีงานซ่อม")