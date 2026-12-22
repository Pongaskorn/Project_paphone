from django.test import TestCase
from django.urls import reverse

from accounts.models import User

from .models import Notification, RepairTicket, StatusLog
from .services import (
    AssignmentError,
    announce_new_ticket,
    assign_ticket,
    assignable_technicians,
    can_work_on,
)


def new_ticket(**kw):
    data = dict(customer_name="ลูกค้า", customer_phone="0812345678", device_model="iPhone 13", symptom="จอแตก")
    data.update(kw)
    return RepairTicket.objects.create(**data)


class AssignmentBase(TestCase):
    def setUp(self):
        mk = User.objects.create_user
        self.owner = mk("owner", password="x", role="owner", first_name="เจ้าของ")
        self.admin = mk("admin1", password="x", role="admin", first_name="แอดมิน")
        self.tech1 = mk("tech1", password="x", role="technician", first_name="ช่างเอก")
        self.tech2 = mk("tech2", password="x", role="technician", first_name="ช่างบี")
        self.member = mk("member", password="x", role="user")
        self.ticket = new_ticket()
        self.assign_url = reverse("dashboard:assign", args=[self.ticket.pk])

    def assign(self, user, technician):
        self.client.force_login(user)
        return self.client.post(self.assign_url, {"technician": technician.pk if technician else ""})


class AssignTests(AssignmentBase):
    def test_owner_assigns_technician_with_log_and_notifications(self):
        r = self.assign(self.owner, self.tech1)
        self.assertEqual(r.status_code, 302)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.technician, self.tech1)
        log = StatusLog.objects.get(ticket=self.ticket)
        self.assertIn("มอบหมายงานให้ ช่างเอก", log.note)
        self.assertEqual(log.changed_by, self.owner)
        self.assertEqual(log.old_status, log.new_status)  # ไม่ใช่การเปลี่ยนสถานะ
        # ช่างที่ได้รับงานถูกแจ้ง, แอดมิน (ผู้จัดการอีกคน) ถูกแจ้ง, คนมอบหมายไม่ถูกแจ้งตัวเอง
        self.assertTrue(Notification.objects.filter(recipient=self.tech1, message__contains="คุณได้รับมอบหมายงาน").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.admin).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.owner).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.tech2).exists())

    def test_admin_can_assign_and_reassign_notifies_previous_tech(self):
        self.assign(self.owner, self.tech1)
        self.assign(self.admin, self.tech2)
        self.ticket.refresh_from_db()
        self.assertEqual(self.ticket.technician, self.tech2)
        self.assertTrue(Notification.objects.filter(recipient=self.tech1, message__contains="ย้ายไปให้ ช่างบี").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.tech2, message__contains="คุณได้รับมอบหมายงาน").exists())
        self.assertIn("ย้ายจาก ช่างเอก", StatusLog.objects.filter(ticket=self.ticket).first().note)

    def test_unassign(self):
        self.assign(self.owner, self.tech1)
        self.assign(self.owner, None)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.technician)
        self.assertIn("ยกเลิกการมอบหมาย", StatusLog.objects.filter(ticket=self.ticket).first().note)
        self.assertTrue(Notification.objects.filter(recipient=self.tech1, message__contains="ยกเลิกการมอบหมาย").exists())

    def test_same_technician_is_noop(self):
        self.assign(self.owner, self.tech1)
        logs, notes = StatusLog.objects.count(), Notification.objects.count()
        self.assign(self.owner, self.tech1)
        self.assertEqual((StatusLog.objects.count(), Notification.objects.count()), (logs, notes))
        self.assign(self.owner, None)
        self.assign(self.owner, None)  # ยกเลิกซ้ำ ไม่มีอะไรเกิดขึ้น
        self.assertEqual(StatusLog.objects.count(), logs + 1)

    def test_only_owner_and_admin_can_assign(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.assign_url, {"technician": self.tech1.pk}).status_code, 302)
        for user in (self.tech1, self.member):
            self.assertEqual(self.assign(user, self.tech1).status_code, 403)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.technician)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.assign_url).status_code, 405)  # ต้องเป็น POST

    def test_cannot_assign_non_technician_inactive_or_invalid(self):
        for value in (self.admin.pk, self.owner.pk, self.member.pk, "abc", 99999):
            self.client.force_login(self.owner)
            r = self.client.post(self.assign_url, {"technician": value})
            self.assertEqual(r.status_code, 302)
            self.ticket.refresh_from_db()
            self.assertIsNone(self.ticket.technician, value)
        self.tech2.is_active = False
        self.tech2.save()
        self.assign(self.owner, self.tech2)
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.technician)
        with self.assertRaises(AssignmentError):
            assign_ticket(self.ticket, self.admin, self.owner)

    def test_open_redirect_blocked(self):
        self.client.force_login(self.owner)
        r = self.client.post(self.assign_url, {"technician": self.tech1.pk, "next": "https://evil.example/"})
        self.assertRedirects(r, reverse("dashboard:manage"))

    def test_assignable_technicians_counts_open_jobs_only(self):
        t2, t3 = new_ticket(), new_ticket(status="completed")
        for t in (self.ticket, t2, t3):
            t.technician = self.tech1
            t.save()
        techs = {u.username: u.open_jobs for u in assignable_technicians()}
        self.assertEqual(techs, {"tech1": 2, "tech2": 0})  # ไม่นับงานที่เสร็จแล้ว และไม่มี owner/admin

    def test_deleting_technician_account_unassigns_ticket(self):
        self.ticket.technician = self.tech1
        self.ticket.save()
        self.tech1.delete()
        self.ticket.refresh_from_db()
        self.assertIsNone(self.ticket.technician)

    def test_can_work_on(self):
        self.ticket.technician = self.tech1
        self.assertTrue(can_work_on(self.owner, self.ticket))
        self.assertTrue(can_work_on(self.admin, self.ticket))
        self.assertTrue(can_work_on(self.tech1, self.ticket))
        self.assertFalse(can_work_on(self.tech2, self.ticket))
        self.assertFalse(can_work_on(self.member, self.ticket))


class TechnicianScopeTests(AssignmentBase):
    def setUp(self):
        super().setUp()
        self.mine = self.ticket
        self.mine.technician = self.tech1
        self.mine.save()
        self.theirs = new_ticket(device_model="Samsung", technician=self.tech2)
        self.unassigned = new_ticket(device_model="Oppo")

    def test_dashboard_shows_only_own_tickets(self):
        self.client.force_login(self.tech1)
        r = self.client.get(reverse("tech:dashboard"))
        self.assertEqual([t.pk for t in r.context["tickets"]], [self.mine.pk])
        self.assertEqual(r.context["total"], 1)
        self.assertContains(r, "งานของฉัน")

    def test_search_cannot_reveal_other_techs_tickets(self):
        self.client.force_login(self.tech1)
        r = self.client.get(reverse("tech:dashboard"), {"q": "Samsung"})
        self.assertEqual(list(r.context["tickets"]), [])

    def test_manager_dashboard_shows_all_with_assignment_labels(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("tech:dashboard"))
        self.assertEqual(len(r.context["tickets"]), 3)
        self.assertContains(r, "รอมอบหมายช่าง")

    def test_tech_can_open_edit_own_ticket(self):
        self.client.force_login(self.tech1)
        self.assertEqual(self.client.get(reverse("tech:detail", args=[self.mine.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("tech:edit", args=[self.mine.pk])).status_code, 200)

    def test_tech_blocked_from_other_and_unassigned_tickets(self):
        self.client.force_login(self.tech1)
        for t in (self.theirs, self.unassigned):
            self.assertEqual(self.client.get(reverse("tech:detail", args=[t.pk])).status_code, 403)
            self.assertEqual(self.client.get(reverse("tech:edit", args=[t.pk])).status_code, 403)
            self.assertEqual(self.client.post(reverse("tech:delete", args=[t.pk])).status_code, 403)
            r = self.client.post(reverse("tech:detail", args=[t.pk]), {"status": "completed", "note": "x"})
            self.assertEqual(r.status_code, 403)
            t.refresh_from_db()
            self.assertNotEqual(t.status, "completed")
        self.assertEqual(RepairTicket.objects.count(), 3)

    def test_tech_can_update_status_of_own_ticket(self):
        self.client.force_login(self.tech1)
        r = self.client.post(reverse("tech:detail", args=[self.mine.pk]), {"status": "repairing", "note": ""})
        self.assertRedirects(r, reverse("tech:detail", args=[self.mine.pk]))
        self.mine.refresh_from_db()
        self.assertEqual(self.mine.status, "repairing")

    def test_manager_can_open_any_ticket_and_sees_assign_card(self):
        self.client.force_login(self.owner)
        for t in (self.mine, self.theirs, self.unassigned):
            r = self.client.get(reverse("tech:detail", args=[t.pk]))
            self.assertContains(r, reverse("dashboard:assign", args=[t.pk]))
        r = self.client.get(reverse("tech:detail", args=[self.unassigned.pk]))
        self.assertContains(r, "ยังไม่มีช่างรับผิดชอบ")
        self.assertContains(r, "ช่างเอก · งานค้าง 1")

    def test_tech_sees_no_assign_form(self):
        self.client.force_login(self.tech1)
        r = self.client.get(reverse("tech:detail", args=[self.mine.pk]))
        self.assertNotContains(r, reverse("dashboard:assign", args=[self.mine.pk]))
        self.assertContains(r, "ช่างผู้รับผิดชอบ")

    def test_history_limited_to_own_tickets_for_tech(self):
        same_phone_mine = new_ticket(technician=self.tech1, device_model="Mine2")
        new_ticket(technician=self.tech2, device_model="Other2")  # เบอร์เดียวกัน แต่เป็นงานของช่างอื่น
        self.client.force_login(self.tech1)
        r = self.client.get(reverse("tech:detail", args=[self.mine.pk]))
        self.assertEqual([h.pk for h in r.context["history"]], [same_phone_mine.pk])
        self.client.force_login(self.owner)
        r = self.client.get(reverse("tech:detail", args=[self.mine.pk]))
        self.assertEqual(len(r.context["history"]), 4)

    def test_tech_created_ticket_is_assigned_to_self_and_managers_notified(self):
        self.client.force_login(self.tech1)
        r = self.client.post(
            reverse("tech:create"),
            {"customer_name": "หน้าร้าน", "customer_phone": "0899999999", "device_model": "Vivo",
             "symptom": "แบตเสื่อม", "status": "new", "note": ""},
        )
        t = RepairTicket.objects.get(device_model="Vivo")
        self.assertRedirects(r, reverse("tech:detail", args=[t.pk]))
        self.assertEqual(t.technician, self.tech1)
        self.assertTrue(Notification.objects.filter(recipient=self.owner, ticket=t).exists())

    def test_manager_created_ticket_is_unassigned(self):
        self.client.force_login(self.owner)
        self.client.post(
            reverse("tech:create"),
            {"customer_name": "หน้าร้าน", "customer_phone": "0899999999", "device_model": "Vivo",
             "symptom": "แบตเสื่อม", "status": "new", "note": ""},
        )
        self.assertIsNone(RepairTicket.objects.get(device_model="Vivo").technician)

    def test_new_customer_ticket_notifies_managers_not_technicians(self):
        Notification.objects.all().delete()
        t = new_ticket()
        announce_new_ticket(t, actor=None)
        self.assertEqual(
            set(Notification.objects.values_list("recipient__username", flat=True)), {"owner", "admin1"}
        )
        self.assertIn("รอมอบหมายช่าง", Notification.objects.first().message)

    def test_notification_for_moved_ticket_does_not_403(self):
        self.client.force_login(self.owner)
        self.client.post(self.assign_url, {"technician": self.tech2.pk})  # ย้าย mine จาก tech1 -> tech2
        note = Notification.objects.get(recipient=self.tech1, message__contains="ย้ายไปให้")
        self.client.force_login(self.tech1)
        r = self.client.get(reverse("tech:notification_open", args=[note.pk]))
        self.assertRedirects(r, reverse("tech:notifications"))
        note.refresh_from_db()
        self.assertTrue(note.is_read)

    def test_notification_opens_ticket_when_allowed(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("dashboard:assign", args=[self.unassigned.pk]), {"technician": self.tech1.pk})
        note = Notification.objects.get(recipient=self.tech1, message__contains="คุณได้รับมอบหมายงาน")
        self.client.force_login(self.tech1)
        r = self.client.get(reverse("tech:notification_open", args=[note.pk]))
        self.assertRedirects(r, reverse("tech:detail", args=[self.unassigned.pk]))

    def test_stock_movement_ticket_link_hidden_from_tech(self):
        from inventory.models import Part
        from inventory.services import receive_stock, use_part

        part = Part.objects.create(sku="P9", name="จอ", sell_price=100)
        receive_stock(part, 5)
        use_part(self.theirs, part, 1, self.owner)
        self.client.force_login(self.tech1)
        r = self.client.get(reverse("inventory:detail", args=[part.pk]))
        self.assertContains(r, self.theirs.ticket_code)
        self.assertNotContains(r, reverse("tech:detail", args=[self.theirs.pk]))


class ManageViewTests(AssignmentBase):
    def setUp(self):
        super().setUp()
        self.a = new_ticket(technician=self.tech1)
        self.b = new_ticket(technician=self.tech2, status="repairing")
        self.c = new_ticket()
        self.url = reverse("dashboard:manage")
        self.client.force_login(self.owner)

    def pks(self, **params):
        return {t.pk for t in self.client.get(self.url, params).context["tickets"]}

    def test_filter_by_technician(self):
        self.assertEqual(self.pks(), {self.ticket.pk, self.a.pk, self.b.pk, self.c.pk})
        self.assertEqual(self.pks(tech=self.tech1.pk), {self.a.pk})
        self.assertEqual(self.pks(tech="none"), {self.ticket.pk, self.c.pk})
        self.assertEqual(self.pks(tech="abc"), {self.ticket.pk, self.a.pk, self.b.pk, self.c.pk})
        self.assertEqual(self.pks(tech=self.tech2.pk, status="repairing"), {self.b.pk})
        self.assertEqual(self.pks(tech=self.tech1.pk, status="repairing"), set())

    def test_counts_follow_technician_filter(self):
        r = self.client.get(self.url, {"tech": self.tech2.pk})
        self.assertEqual(r.context["total"], 1)
        counts = {s["value"]: s["count"] for s in r.context["stats"]}
        self.assertEqual(counts["repairing"], 1)
        self.assertEqual(counts["new"], 0)

    def test_assign_dropdown_rendered_per_row(self):
        r = self.client.get(self.url)
        self.assertContains(r, reverse("dashboard:assign", args=[self.a.pk]))
        self.assertContains(r, "ช่างเอก (1)")

    def test_admin_can_use_manage_page_and_technician_cannot(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.force_login(self.tech1)
        self.assertEqual(self.client.get(self.url).status_code, 403)
