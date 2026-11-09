from django.core.management.base import BaseCommand

from core import calls, follow_up_auto, lead_alerts, lead_inbox, lead_sequence, ninety_sync, reminders, task_reminders


class Command(BaseCommand):
    help = ("The hourly job: text tomorrow's customers an appointment reminder, and send each person their morning task list. "
            "Safe to run every hour; nobody is texted or emailed twice.")

    def handle(self, *args, **options):
        r = reminders.run_auto()
        self.stdout.write(f"Reminders: {r['sent']} sent, {r['failed']} failed, {r['skipped']} skipped. {r['note']}".strip())
        t = task_reminders.run_auto()
        self.stdout.write(f"Task reminders: {t['emails']} emails, {t['texts']} texts, {t['failed']} failed, {t['skipped']} skipped. {t['note']}".strip())
        try:
            f = follow_up_auto.run_auto()
            self.stdout.write(f"Estimate follow-ups: {f['sent']} sent, {f['failed']} failed, {f['skipped']} not due. {f['note']}".strip())
        except Exception as exc:                                    # a follow-up problem must never stop the other jobs
            self.stdout.write(f"Estimate follow-ups: not run ({exc.__class__.__name__}).")
        try:
            a = lead_alerts.run_auto()
            self.stdout.write(f"New lead alerts: {a['alerts']} sent, {a['nudges']} nudges. {a['note']}".strip())
        except Exception as exc:                                    # an alert problem must never stop the other jobs
            self.stdout.write(f"New lead alerts: not run ({exc.__class__.__name__}).")
        try:
            from core import after_hours
            ah = after_hours.run_auto()
            self.stdout.write(f"After-hours alerts: {ah['retried']} retried, {ah['nudges']} nudges. {ah['note']}".strip())
        except Exception as exc:                                    # an alert problem must never stop the other jobs
            self.stdout.write(f"After-hours alerts: not run ({exc.__class__.__name__}).")
        try:
            from core import storms
            st = storms.run_auto()
            self.stdout.write(f"Storm texts: {st['new_events']} new storms, {st['sent']} sent, {st['failed']} failed, {st['skipped']} skipped. {st['note']}".strip())
        except Exception as exc:                                    # a storm-text problem must never stop the other jobs
            self.stdout.write(f"Storm texts: not run ({exc.__class__.__name__}).")
        try:
            from core import qbo_costs
            qc = qbo_costs.run_auto()
            if qc["ran"]:
                self.stdout.write(f"QuickBooks job costs: {qc['note']}")
        except Exception as exc:                                    # a cost-pull problem must never stop the other jobs
            self.stdout.write(f"QuickBooks job costs: not run ({exc.__class__.__name__}).")
        if lead_inbox.imap_configured():
            r = lead_inbox.poll()                                   # poll() never raises
            self.stdout.write(f"Email inbox: {r['found']} replies from leads. {r['error']}".strip())
        try:
            e = lead_sequence.run_auto()
            self.stdout.write(f"New lead follow-up: {e['sent']} steps done ({e['texts']} texts, {e['calls']} call reminders), {e['failed']} failed. {e['note']}".strip())
        except Exception as exc:                                    # a lead-email problem must never stop the other jobs
            self.stdout.write(f"New lead emails: not run ({exc.__class__.__name__}).")
        try:
            from core import workflows
            w = workflows.run_all()
            self.stdout.write(f"Automations: {w['done']} done, {w['skipped']} skipped, {w['failed']} failed.")
        except Exception as exc:                                    # an automation problem must never stop the other jobs
            self.stdout.write(f"Automations: not run ({exc.__class__.__name__}).")
        try:
            from core import report_mail
            r = report_mail.run_due()
            if r["sent"] or r["failed"]:
                self.stdout.write(f"Report emails: {r['sent']} sent, {r['failed']} failed.")
        except Exception as exc:                                    # a report email problem must never stop the other jobs
            self.stdout.write(f"Report emails: not run ({exc.__class__.__name__}).")
        try:
            from core import marketing_schedule
            m = marketing_schedule.run_due()
            if m["posted"] or m["failed"]:
                self.stdout.write(f"Scheduled posts: {m['posted']} posted, {m['failed']} failed.")
        except Exception as exc:                                    # a marketing problem must never stop the other jobs
            self.stdout.write(f"Scheduled posts: not run ({exc.__class__.__name__}).")
        try:
            n = ninety_sync.auto_push()
        except Exception as exc:                                    # the Ninety push must never stop the reminders above
            self.stdout.write(f"Ninety: not sent ({exc.__class__.__name__}).")
        else:
            if n is not None:
                self.stdout.write(f"Ninety: {sum(1 for r in n if r['status'] == 'sent')} sent, {sum(1 for r in n if r['status'] == 'failed')} failed.")
        try:
            swept, purged, written = calls.sweep(), calls.purge(), calls.transcribe_pending()
        except Exception as exc:                                    # call housekeeping must never stop the jobs above
            self.stdout.write(f"Calls: housekeeping not run ({exc.__class__.__name__}).")
        else:
            if swept or purged or written:
                self.stdout.write(f"Calls: {swept} missed calls written down, {purged} old recordings deleted, {written} calls written out.")
