from datetime import date
from io import StringIO

from rest_framework.test import APITestCase
from django.test import override_settings
from django.utils import timezone
from django.core.management import call_command

from .models import (
    AcademicYear, AdmissionSetting, AdmissionFee, Application, Class, FeePayment,
    FeeStructure, Result, Staff, StaffSalary, Student, User, score_limits_for_grade,
)
from .views import _mark_application_paid


class StaffSalaryTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            username='salary-manager', password='pw12345!', role='management'
        )
        self.staff_user = User.objects.create_user(
            username='salary-staff', password='pw12345!', first_name='Ada', last_name='Staff', role='staff'
        )
        self.staff = Staff.objects.create(
            user=self.staff_user,
            staff_id='ST-001',
            bank_name='Access Bank',
            account_number='0123456789',
        )
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31)
        )
        StaffSalary.objects.create(
            staff=self.staff,
            academic_year=self.year,
            month=8,
            amount=150000,
            paid_date=date(2026, 8, 25),
            voucher_number='AUG-001',
            account_name='Ada Staff',
            account_number='0123456789',
            bank_name='Access Bank',
        )
        self.client.force_authenticate(user=self.manager)

    def test_carry_forward_copies_salary_and_exposes_bank_details(self):
        response = self.client.post(
            '/api/staff-salaries/carry-forward/',
            {'academic_year': self.year.id, 'month': 8},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['created'], 1)
        copied = StaffSalary.objects.get(staff=self.staff, academic_year=self.year, month=9)
        self.assertEqual(copied.amount, 150000)
        self.assertEqual(copied.voucher_number, 'AUG-001')
        self.assertEqual(copied.account_name, 'Ada Staff')
        self.assertEqual(copied.account_number, '0123456789')
        self.assertEqual(copied.bank_name, 'Access Bank')

        staff_response = self.client.get(f'/api/staff/{self.staff.id}/')
        self.assertEqual(staff_response.status_code, 200)
        self.assertEqual(staff_response.json()['bank_name'], 'Access Bank')
        self.assertEqual(staff_response.json()['account_number'], '0123456789')


class StaffManagementTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            username='staff-manager', password='pw12345!', role='management'
        )
        self.client.force_authenticate(user=self.manager)

    def test_create_staff_with_contact_and_qualification(self):
        user_response = self.client.post(
            '/api/users/',
            {
                'username': 'new-staff',
                'password': 'TestPass123!',
                'first_name': 'New',
                'last_name': 'Staff',
                'role': 'staff',
                'phone_number': '08012345678',
                'address': '12 Test Street',
            },
            format='json',
        )
        self.assertEqual(user_response.status_code, 201)

        staff_response = self.client.post(
            '/api/staff/',
            {
                'user': user_response.json()['id'],
                'staff_id': 'ST-100',
                'designation': 'nanny',
                'qualification': 'NCE',
            },
            format='json',
        )
        self.assertEqual(staff_response.status_code, 201)
        self.assertEqual(staff_response.json()['qualification'], 'NCE')

    def test_update_staff_contact_and_qualification(self):
        staff_user = User.objects.create_user(
            username='existing-staff', password='pw12345!', first_name='Existing', role='staff'
        )
        staff = Staff.objects.create(user=staff_user, staff_id='ST-101')

        user_response = self.client.patch(
            f'/api/users/{staff_user.id}/',
            {'phone_number': '08098765432', 'address': '45 Updated Avenue'},
            format='json',
        )
        self.assertEqual(user_response.status_code, 200)

        staff_response = self.client.patch(
            f'/api/staff/{staff.id}/',
            {'qualification': 'B.Ed'},
            format='json',
        )
        self.assertEqual(staff_response.status_code, 200)
        self.assertEqual(staff_response.json()['qualification'], 'B.Ed')


class FeeResolutionTests(APITestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            username='fee-manager', password='pw12345!', role='management'
        )
        self.year = AcademicYear.objects.create(
            name='2027-2028', start_date=date(2027, 9, 1), end_date=date(2028, 7, 31), is_active=True
        )
        self.class_a = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.class_b = Class.objects.create(name='JSS 1 B', grade=7, section='B', academic_year=self.year)
        self.student_user = User.objects.create_user(
            username='returning-student', password='pw12345!', first_name='Returning', last_name='Student', role='student'
        )
        self.student = Student.objects.create(
            user=self.student_user,
            student_id='STD-001',
            current_class=self.class_a,
            gender='female',
            department='science',
            student_type='returning',
        )
        self.generic_new = FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='new', amount=100000
        )
        self.generic_returning = FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='returning', amount=120000
        )
        self.section_override = FeeStructure.objects.create(
            academic_year=self.year, grade=7, section='A', fee_type='tuition',
            gender='female', department='science', student_type='returning', amount=150000
        )
        self.client.force_authenticate(user=self.manager)

    def test_fee_display_uses_specific_returning_section_rate(self):
        response = self.client.get(
            '/api/fees/student-term-fee/',
            {'student_id': self.student.id, 'academic_year': self.year.id},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['fee'], 150000.0)
        self.assertEqual(response.json()['rate_section'], 'A')

    def test_payment_creation_uses_same_specific_rate(self):
        response = self.client.post(
            '/api/fee-payments/',
            {
                'student': self.student.id,
                'fee_structure': self.generic_new.id,
                'academic_year': self.year.id,
                'term': 'first',
                'amount_paid': 150000,
                'total_amount': 100000,
                'due_date': '2027-10-31',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 201)
        payment = FeePayment.objects.get(student=self.student, term='first')
        self.assertEqual(payment.total_amount, 150000)
        self.assertEqual(payment.fee_structure_id, self.section_override.id)

    def test_returning_without_override_uses_returning_grade_rate(self):
        user = User.objects.create_user(
            username='returning-b-student', password='pw12345!', role='student'
        )
        student = Student.objects.create(
            user=user,
            student_id='STD-002',
            current_class=self.class_b,
            gender='male',
            department='arts',
            student_type='returning',
        )

        response = self.client.get(
            '/api/fees/student-term-fee/',
            {'student_id': student.id, 'academic_year': self.year.id},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['fee'], 120000.0)
        self.assertEqual(response.json()['rate_section'], '')

    def test_new_student_uses_new_intake_rate(self):
        user = User.objects.create_user(
            username='new-student', password='pw12345!', role='student'
        )
        student = Student.objects.create(
            user=user,
            student_id='STD-003',
            current_class=self.class_a,
            gender='female',
            department='science',
            student_type='new',
        )

        response = self.client.get(
            '/api/fees/student-term-fee/',
            {'student_id': student.id, 'academic_year': self.year.id},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['fee'], 100000.0)
        self.assertEqual(response.json()['rate_student_type'], 'new')

    def test_repair_command_updates_existing_payment_total_and_status(self):
        payment = FeePayment.objects.create(
            student=self.student,
            fee_structure=self.generic_new,
            academic_year=self.year,
            term='first',
            amount_paid=150000,
            total_amount=100000,
            due_date=date(2027, 10, 31),
            status=FeePayment.PaymentStatus.PAID,
        )
        output = StringIO()
        call_command('repair_fee_payments', '--apply', stdout=output)

        payment.refresh_from_db()
        self.assertEqual(payment.total_amount, 150000)
        self.assertEqual(payment.fee_structure_id, self.section_override.id)
        self.assertEqual(payment.status, FeePayment.PaymentStatus.PAID)
        self.assertIn('Repaired 1 payment(s).', output.getvalue())


class AdmissionFlowTests(APITestCase):
    """
    Covers the applicant journey end to end. Applicants have no account, so
    every public call below is unauthenticated on purpose.
    """

    def setUp(self):
        self.year = AcademicYear.objects.create(
            name='2026-2027',
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 31),
            is_active=True,
        )
        self.setting = AdmissionSetting.objects.create(
            academic_year=self.year, is_open=True
        )
        AdmissionFee.objects.create(setting=self.setting, level=7, amount=15000)
        AdmissionFee.objects.create(setting=self.setting, level=-3, amount=5000)

    def start_application(self, **overrides):
        payload = {
            'first_name': 'Amina',
            'last_name': 'Bello',
            'date_of_birth': '2014-03-12',
            'contact_email': 'parent@example.com',
            'contact_phone': '08030000001',
            'level': 7,
        }
        payload.update(overrides)
        return self.client.post(
            '/api/admissions/start/', payload, content_type='application/json'
        )

    def complete_form(self, reference):
        return self.client.patch(
            f'/api/admissions/{reference}/save/',
            {
                'gender': 'female',
                'state_of_origin': 'Taraba',
                'lga': 'Jalingo',
                'home_address': '12 Hammaruwa Way',
                'guardian_name': 'Musa Bello',
                'guardian_relationship': 'Father',
                'guardian_phone': '08030000001',
                'guardian_address': '12 Hammaruwa Way',
            },
            content_type='application/json',
        )

    # --- public info ---

    def test_info_lists_only_levels_with_a_fee(self):
        response = self.client.get('/api/admissions/info/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body['is_open'])
        labels = [level['label'] for level in body['levels']]
        self.assertEqual(labels, ['Pre-Nursery', 'JSS 1'])
        self.assertEqual(body['levels'][1]['fee'], 15000.0)

    def test_info_reports_closed_when_window_shut(self):
        self.setting.is_open = False
        self.setting.save()
        response = self.client.get('/api/admissions/info/')
        self.assertFalse(response.json()['is_open'])

    def test_closed_window_blocks_new_applications(self):
        self.setting.is_open = False
        self.setting.save()
        self.assertEqual(self.start_application().status_code, 400)

    def test_past_closing_date_blocks_new_applications(self):
        self.setting.closes_on = date(2020, 1, 1)
        self.setting.save()
        self.assertEqual(self.start_application().status_code, 400)

    # --- step 1 ---

    def test_start_creates_pending_application_with_reference(self):
        response = self.start_application()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body['status'], 'pending_payment')
        self.assertEqual(body['fee_amount'], 15000.0)
        self.assertTrue(body['reference'].startswith('LAZ-'))
        self.assertNotIn('/', body['reference'])

    def test_start_rejects_level_without_a_fee(self):
        response = self.start_application(level=12)
        self.assertEqual(response.status_code, 400)

    def test_start_rejects_future_date_of_birth(self):
        response = self.start_application(date_of_birth='2999-01-01')
        self.assertEqual(response.status_code, 400)

    def test_references_are_unique(self):
        first = self.start_application().json()['reference']
        second = self.start_application(contact_phone='08030000002').json()['reference']
        self.assertNotEqual(first, second)

    # --- payment gating ---

    def test_form_cannot_be_saved_before_payment(self):
        reference = self.start_application().json()['reference']
        response = self.complete_form(reference)
        self.assertEqual(response.status_code, 402)

    def test_submit_blocked_before_payment(self):
        reference = self.start_application().json()['reference']
        response = self.client.post(f'/api/admissions/{reference}/submit/')
        self.assertEqual(response.status_code, 402)

    def test_marking_paid_is_idempotent(self):
        reference = self.start_application().json()['reference']
        application = Application.objects.get(reference=reference)

        _mark_application_paid(application, 'TX-1', 15000.0, reference)
        first_paid_at = application.paid_at

        _mark_application_paid(application, 'TX-2', 99999.0, reference)
        application.refresh_from_db()

        self.assertEqual(application.paid_at, first_paid_at)
        self.assertEqual(application.transaction_id, 'TX-1')
        self.assertEqual(float(application.amount_paid), 15000.0)

    # --- lookup ---

    def test_lookup_by_phone_and_dob(self):
        self.start_application()
        response = self.client.post(
            '/api/admissions/lookup/',
            {'identifier': '08030000001', 'date_of_birth': '2014-03-12'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        found = response.json()['applications'][0]
        self.assertFalse(found['is_paid'])
        self.assertFalse(found['can_print'])
        self.assertEqual(found['status_display'], 'Awaiting Payment')

    def test_lookup_by_email_and_dob(self):
        self.start_application()
        response = self.client.post(
            '/api/admissions/lookup/',
            {'identifier': 'parent@example.com', 'date_of_birth': '2014-03-12'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)

    def test_lookup_requires_matching_date_of_birth(self):
        self.start_application()
        response = self.client.post(
            '/api/admissions/lookup/',
            {'identifier': '08030000001', 'date_of_birth': '2000-01-01'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 404)

    def test_lookup_requires_both_fields(self):
        self.start_application()
        response = self.client.post(
            '/api/admissions/lookup/',
            {'identifier': '08030000001'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_siblings_sharing_a_phone_are_told_apart_by_dob(self):
        self.start_application(first_name='Amina', date_of_birth='2014-03-12')
        self.start_application(first_name='Yusuf', date_of_birth='2016-08-04')

        response = self.client.post(
            '/api/admissions/lookup/',
            {'identifier': '08030000001', 'date_of_birth': '2016-08-04'},
            content_type='application/json',
        )
        applications = response.json()['applications']
        self.assertEqual(len(applications), 1)
        self.assertEqual(applications[0]['full_name'], 'Yusuf Bello')

    # --- form completion and submission ---

    def test_submit_rejected_while_required_fields_missing(self):
        reference = self.start_application().json()['reference']
        application = Application.objects.get(reference=reference)
        _mark_application_paid(application, 'TX-1', 15000.0, reference)

        response = self.client.post(f'/api/admissions/{reference}/submit/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('guardian_name', response.json()['missing_fields'])

    def test_full_journey_from_payment_to_printable(self):
        reference = self.start_application().json()['reference']
        application = Application.objects.get(reference=reference)
        _mark_application_paid(application, 'TX-1', 15000.0, reference)
        application.refresh_from_db()
        self.assertEqual(application.status, 'paid')

        saved = self.complete_form(reference)
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()['missing_fields'], [])

        submitted = self.client.post(f'/api/admissions/{reference}/submit/')
        self.assertEqual(submitted.status_code, 200)
        self.assertEqual(submitted.json()['status'], 'submitted')

        lookup = self.client.post(
            '/api/admissions/lookup/',
            {'identifier': '08030000001', 'date_of_birth': '2014-03-12'},
            content_type='application/json',
        )
        self.assertTrue(lookup.json()['applications'][0]['can_print'])

    def test_submitted_form_cannot_be_edited(self):
        reference = self.start_application().json()['reference']
        application = Application.objects.get(reference=reference)
        _mark_application_paid(application, 'TX-1', 15000.0, reference)
        self.complete_form(reference)
        self.client.post(f'/api/admissions/{reference}/submit/')

        response = self.client.patch(
            f'/api/admissions/{reference}/save/',
            {'gender': 'male'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 409)

    def test_resubmitting_is_a_no_op(self):
        reference = self.start_application().json()['reference']
        application = Application.objects.get(reference=reference)
        _mark_application_paid(application, 'TX-1', 15000.0, reference)
        self.complete_form(reference)

        first = self.client.post(f'/api/admissions/{reference}/submit/')
        second = self.client.post(f'/api/admissions/{reference}/submit/')
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()['submitted_at'], second.json()['submitted_at'])

    def test_passport_photo_comes_back_as_an_absolute_url(self):
        """
        Without the request in serializer context DRF returns a bare
        /media/... path, which the frontend resolves against its own origin
        and fails to load. Also checks the file is genuinely served.
        """
        import io
        import shutil
        import tempfile
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        media_root = tempfile.mkdtemp()
        # Windows keeps the handle open behind FileResponse, so ignore_errors.
        self.addCleanup(shutil.rmtree, media_root, ignore_errors=True)

        with override_settings(MEDIA_ROOT=media_root):
            self._assert_photo_round_trip()

    def _assert_photo_round_trip(self):
        import io
        from urllib.parse import urlparse
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        reference = self.start_application().json()['reference']
        application = Application.objects.get(reference=reference)
        _mark_application_paid(application, 'TX-1', 15000.0, reference)

        buffer = io.BytesIO()
        Image.new('RGB', (10, 10), 'blue').save(buffer, format='JPEG')
        buffer.seek(0)
        photo = SimpleUploadedFile('passport.jpg', buffer.read(), content_type='image/jpeg')

        upload = self.client.patch(
            f'/api/admissions/{reference}/save/',
            {'passport_photo': photo},
            format='multipart',
        )
        self.assertEqual(upload.status_code, 200, upload.content)

        detail = self.client.get(f'/api/admissions/{reference}/')
        url = detail.json()['passport_photo']
        self.assertTrue(url.startswith('http'), f'expected absolute URL, got {url!r}')
        self.assertIn('/media/admissions/photos/', url)

        # And the file is actually reachable at that URL, not just referenced.
        served = self.client.get(urlparse(url).path)
        self.assertEqual(served.status_code, 200)
        served.close()

    def test_fee_webhook_routes_admission_payments(self):
        """
        Flutterwave allows one webhook URL per account and the fee endpoint is
        the one registered, so admission payments must be handled there too.
        """
        from unittest.mock import patch

        reference = self.start_application().json()['reference']

        payload = {
            'event': 'charge.completed',
            'data': {
                'id': 55501,
                'tx_ref': reference,
                'status': 'successful',
                'currency': 'NGN',
                'amount': 15000,
            },
        }

        with patch(
            'core.views._verify_with_flutterwave',
            return_value={'amount': 15000, 'status': 'successful', 'currency': 'NGN'},
        ):
            response = self.client.post(
                '/api/payments/webhook/', payload, content_type='application/json',
            )

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['status'], 'recorded')

        application = Application.objects.get(reference=reference)
        self.assertIsNotNone(application.paid_at)
        self.assertEqual(application.status, 'paid')
        self.assertEqual(application.transaction_id, '55501')

    def test_fee_webhook_replay_does_not_double_record(self):
        from unittest.mock import patch

        reference = self.start_application().json()['reference']
        payload = {
            'event': 'charge.completed',
            'data': {
                'id': 55502, 'tx_ref': reference, 'status': 'successful',
                'currency': 'NGN', 'amount': 15000,
            },
        }

        with patch(
            'core.views._verify_with_flutterwave',
            return_value={'amount': 15000, 'status': 'successful', 'currency': 'NGN'},
        ):
            first = self.client.post(
                '/api/payments/webhook/', payload, content_type='application/json',
            )
            second = self.client.post(
                '/api/payments/webhook/', payload, content_type='application/json',
            )

        self.assertEqual(first.json()['status'], 'recorded')
        self.assertEqual(second.json()['status'], 'already_recorded')

    def test_unknown_reference_is_404(self):
        response = self.client.get('/api/admissions/LAZ-2026-NOPE99/')
        self.assertEqual(response.status_code, 404)


class AdmissionManagementTests(APITestCase):
    """Management review side — everything here requires authentication."""

    def setUp(self):
        self.year = AcademicYear.objects.create(
            name='2026-2027',
            start_date=date(2026, 9, 1),
            end_date=date(2027, 7, 31),
            is_active=True,
        )
        self.setting = AdmissionSetting.objects.create(
            academic_year=self.year, is_open=True
        )
        AdmissionFee.objects.create(setting=self.setting, level=7, amount=15000)

        self.manager = User.objects.create_user(
            username='manager', password='pw12345!', role='management'
        )
        self.parent = User.objects.create_user(
            username='someparent', password='pw12345!', role='parent'
        )

    def make_submitted_application(self):
        application = Application.objects.create(
            academic_year=self.year, level=7, fee_amount=15000,
            first_name='Amina', last_name='Bello',
            date_of_birth=date(2014, 3, 12),
            contact_phone='08030000001',
            gender='female', state_of_origin='Taraba', lga='Jalingo',
            home_address='12 Hammaruwa Way', guardian_name='Musa Bello',
            guardian_relationship='Father', guardian_phone='08030000001',
            guardian_address='12 Hammaruwa Way',
        )
        _mark_application_paid(application, 'TX-1', 15000.0, application.reference)
        self.client.post(f'/api/admissions/{application.reference}/submit/')
        application.refresh_from_db()
        return application

    def test_application_list_requires_authentication(self):
        response = self.client.get('/api/applications/')
        self.assertIn(response.status_code, (401, 403))

    def test_parents_cannot_read_applications(self):
        self.client.force_authenticate(user=self.parent)
        response = self.client.get('/api/applications/')
        self.assertEqual(response.status_code, 403)

    def test_management_can_list_applications(self):
        self.make_submitted_application()
        self.client.force_authenticate(user=self.manager)
        response = self.client.get('/api/applications/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        rows = body['results'] if isinstance(body, dict) else body
        self.assertEqual(len(rows), 1)

    def test_management_can_admit(self):
        application = self.make_submitted_application()
        self.client.force_authenticate(user=self.manager)

        response = self.client.post(
            f'/api/applications/{application.id}/decision/',
            {'decision': 'admitted', 'note': 'Strong entrance result'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)

        application.refresh_from_db()
        self.assertEqual(application.status, 'admitted')
        self.assertEqual(application.decided_by, self.manager)
        self.assertIsNotNone(application.decided_at)

    def test_decision_rejected_for_unsubmitted_application(self):
        application = Application.objects.create(
            academic_year=self.year, level=7, fee_amount=15000,
            first_name='Not', last_name='Done',
            date_of_birth=date(2014, 1, 1), contact_phone='08030000005',
        )
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(
            f'/api/applications/{application.id}/decision/',
            {'decision': 'admitted'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_invalid_decision_value_rejected(self):
        application = self.make_submitted_application()
        self.client.force_authenticate(user=self.manager)
        response = self.client.post(
            f'/api/applications/{application.id}/decision/',
            {'decision': 'expelled'},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_admitting_does_not_create_a_user_account(self):
        """The whole point of the design — an applicant never becomes a User."""
        application = self.make_submitted_application()
        before = User.objects.count()

        self.client.force_authenticate(user=self.manager)
        self.client.post(
            f'/api/applications/{application.id}/decision/',
            {'decision': 'admitted'},
            content_type='application/json',
        )

        self.assertEqual(User.objects.count(), before)

    def test_stats_counts_by_status(self):
        self.make_submitted_application()
        self.client.force_authenticate(user=self.manager)
        response = self.client.get('/api/applications/stats/')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['total'], 1)
        self.assertEqual(body['by_status']['submitted'], 1)
        self.assertEqual(body['total_collected'], 15000.0)

    def test_search_filters_by_reference(self):
        application = self.make_submitted_application()
        self.client.force_authenticate(user=self.manager)
        response = self.client.get('/api/applications/', {'search': application.reference})
        body = response.json()
        rows = body['results'] if isinstance(body, dict) else body
        self.assertEqual(len(rows), 1)

        response = self.client.get('/api/applications/', {'search': 'LAZ-0000-ZZZZZZ'})
        body = response.json()
        rows = body['results'] if isinstance(body, dict) else body
        self.assertEqual(len(rows), 0)

    def test_fee_table_replacement(self):
        self.client.force_authenticate(user=self.manager)
        response = self.client.put(
            f'/api/admission-settings/{self.setting.id}/fees/',
            {'fees': [{'level': -3, 'amount': 6000}, {'level': 10, 'amount': 20000}]},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)

        levels = sorted(self.setting.fees.values_list('level', flat=True))
        self.assertEqual(levels, [-3, 10])

    def test_admin_pages_render(self):
        """Admin config passes system checks; make sure the pages actually load."""
        application = self.make_submitted_application()
        admin_user = User.objects.create_superuser(
            username='root', password='pw12345!', email='root@example.com',
        )
        self.client.force_login(admin_user)

        for url in (
            '/admin/core/application/',
            f'/admin/core/application/{application.id}/change/',
            '/admin/core/admissionsetting/',
            f'/admin/core/admissionsetting/{self.setting.id}/change/',
            '/admin/core/admissionfee/',
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_admin_bulk_admit_skips_unsubmitted(self):
        from django.contrib.admin.sites import site
        from django.contrib.messages.storage.fallback import FallbackStorage

        submitted = self.make_submitted_application()
        draft = Application.objects.create(
            academic_year=self.year, level=7, fee_amount=15000,
            first_name='Not', last_name='Done',
            date_of_birth=date(2014, 1, 1), contact_phone='08030000007',
        )

        admin_user = User.objects.create_superuser(
            username='root2', password='pw12345!', email='root2@example.com',
        )
        request = self.client.request().wsgi_request
        request.user = admin_user
        request.session = self.client.session
        request._messages = FallbackStorage(request)

        model_admin = site._registry[Application]
        model_admin.mark_admitted(request, Application.objects.all())

        submitted.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(submitted.status, 'admitted')
        self.assertEqual(draft.status, 'pending_payment')
        self.assertEqual(submitted.decided_by, admin_user)

    def test_fee_table_rejects_unknown_level(self):
        self.client.force_authenticate(user=self.manager)
        response = self.client.put(
            f'/api/admission-settings/{self.setting.id}/fees/',
            {'fees': [{'level': 99, 'amount': 1000}]},
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertTrue(self.setting.fees.exists(), 'existing fees should survive a bad request')


@override_settings(EXAM_PORTAL_API_KEY='test-exam-key')
class ExamPortalRosterTests(APITestCase):
    url = '/api/exam-portal/roster/'

    def test_requires_key(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_lists_management_and_admin_accounts_only(self):
        User.objects.create_user(username='bursar', password='pw12345!', role='management', first_name='Ada', last_name='Obi')
        User.objects.create_user(username='head', password='pw12345!', role='admin')
        User.objects.create_user(username='teacher', password='pw12345!', role='staff')

        response = self.client.get(self.url, HTTP_X_EXAM_PORTAL_KEY='test-exam-key')

        self.assertEqual(response.status_code, 200)
        managers = {m['username']: m for m in response.data['managers']}
        self.assertEqual(set(managers), {'bursar', 'head'})
        self.assertEqual(managers['bursar']['full_name'], 'Ada Obi')
        self.assertEqual(managers['head']['full_name'], 'head')
        self.assertEqual(managers['bursar']['role'], 'management')


class RoleEscalationTests(APITestCase):
    """Nobody but management/admin may create accounts or set a role."""

    def setUp(self):
        self.student = User.objects.create_user(username='stu', password='pw12345!', role='student')
        self.manager = User.objects.create_user(username='boss', password='pw12345!', role='management')

    def test_student_cannot_make_themselves_management(self):
        self.client.force_authenticate(self.student)
        response = self.client.patch('/api/users/update_profile/', {'role': 'management'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.student.refresh_from_db()
        self.assertEqual(self.student.role, 'student')

    def test_student_can_still_edit_their_own_profile(self):
        self.client.force_authenticate(self.student)
        response = self.client.patch(
            '/api/users/update_profile/', {'first_name': 'Ada', 'role': 'student'}, format='json'
        )
        self.assertEqual(response.status_code, 200)
        self.student.refresh_from_db()
        self.assertEqual(self.student.first_name, 'Ada')

    def test_student_cannot_create_accounts(self):
        self.client.force_authenticate(self.student)
        response = self.client.post(
            '/api/users/', {'username': 'sneaky', 'password': 'pw12345!', 'role': 'management'}, format='json'
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(username='sneaky').exists())

    def test_management_can_create_accounts_and_set_roles(self):
        self.client.force_authenticate(self.manager)
        response = self.client.post(
            '/api/users/', {'username': 'newstaff', 'password': 'pw12345!', 'role': 'staff'}, format='json'
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(User.objects.get(username='newstaff').role, 'staff')


@override_settings(EXAM_PORTAL_API_KEY='test-exam-key')
class ExamPortalRosterAccessTests(APITestCase):
    url = '/api/exam-portal/roster/'

    def test_wrong_key_is_rejected(self):
        self.assertEqual(self.client.get(self.url, HTTP_X_EXAM_PORTAL_KEY='wrong').status_code, 401)

    def test_deactivated_managers_are_left_out(self):
        User.objects.create_user(username='left', password='pw12345!', role='management', is_active=False)
        User.objects.create_user(username='here', password='pw12345!', role='management')
        response = self.client.get(self.url, HTTP_X_EXAM_PORTAL_KEY='test-exam-key')
        self.assertEqual([m['username'] for m in response.data['managers']], ['here'])


@override_settings(EXAM_PORTAL_API_KEY='test-exam-key')
class ExamPortalRosterSubjectTests(APITestCase):
    def test_subjects_carry_their_grades(self):
        from .models import Subject
        Subject.objects.create(name='Basic Science', code='BSC', grades=[7, 8, 9])
        Subject.objects.create(name='English', code='ENG', grades=[])
        response = self.client.get('/api/exam-portal/roster/', HTTP_X_EXAM_PORTAL_KEY='test-exam-key')
        grades = {s['name']: s['grades'] for s in response.data['subjects']}
        self.assertEqual(grades, {'Basic Science': [7, 8, 9], 'English': []})


class FeeWebhookTests(FeeResolutionTests):
    """Flutterwave's server-to-server call must record school fees even if the payer's browser never comes back."""

    def post_webhook(self, tx_id, amount, tx_ref, meta=None):
        from unittest.mock import patch

        verified = {'id': tx_id, 'amount': amount, 'status': 'successful', 'currency': 'NGN', 'meta': meta}
        payload = {
            'event': 'charge.completed',
            'data': {'id': tx_id, 'tx_ref': tx_ref, 'status': 'successful', 'currency': 'NGN', 'amount': amount},
        }
        self.client.force_authenticate(user=None)
        with patch('core.views._verify_with_flutterwave', return_value=verified):
            return self.client.post('/api/payments/webhook/', payload, format='json')

    def test_records_payment_for_the_term_in_meta(self):
        meta = {'student_id': self.student.id, 'term': 'second', 'academic_year': self.year.id}
        response = self.post_webhook(70001, 50000, f'school_fee_{self.student_user.id}_1', meta)

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['status'], 'recorded')
        payment = FeePayment.objects.get()
        self.assertEqual((payment.student, payment.term, payment.academic_year), (self.student, 'second', self.year))
        self.assertEqual(float(payment.amount_paid), 50000)
        self.assertEqual(float(payment.total_amount), 150000)  # the student's specific section rate
        self.assertEqual(payment.status, 'partial')
        self.assertEqual(payment.payment_method, 'flutterwave')
        self.assertEqual(payment.transaction_id, '70001')

    def test_old_payment_without_meta_uses_tx_ref_and_first_unpaid_term(self):
        response = self.post_webhook(70002, 150000, f'school_fee_{self.student_user.id}_2')

        self.assertEqual(response.json()['status'], 'recorded')
        payment = FeePayment.objects.get()
        self.assertEqual((payment.term, payment.status), ('first', 'paid'))

    def test_parent_payment_for_a_child(self):
        parent = User.objects.create_user(username='parent1', password='pw12345!', role='parent')
        meta = {'student_id': self.student.id, 'term': 'first', 'academic_year': self.year.id}
        response = self.post_webhook(70003, 150000, f'school_fee_{parent.id}_3', meta)

        self.assertEqual(response.json()['status'], 'recorded')
        self.assertEqual(FeePayment.objects.get().student, self.student)

    def test_replay_does_not_double_record(self):
        meta = {'student_id': self.student.id, 'term': 'first', 'academic_year': self.year.id}
        self.post_webhook(70004, 50000, f'school_fee_{self.student_user.id}_4', meta)
        second = self.post_webhook(70004, 50000, f'school_fee_{self.student_user.id}_4', meta)

        self.assertEqual(second.json()['status'], 'already_recorded')
        self.assertEqual(float(FeePayment.objects.get().amount_paid), 50000)

    def test_unverified_payment_is_not_recorded(self):
        from unittest.mock import patch

        payload = {'event': 'charge.completed', 'data': {
            'id': 70005, 'tx_ref': f'school_fee_{self.student_user.id}_5', 'status': 'successful',
            'currency': 'NGN', 'amount': 150000,
        }}
        with patch('core.views._verify_with_flutterwave', return_value=None):
            response = self.client.post('/api/payments/webhook/', payload, format='json')

        self.assertEqual(response.json()['status'], 'verification_failed')
        self.assertFalse(FeePayment.objects.exists())


class FeeStructureDeleteTests(FeeResolutionTests):
    """Deleting a fee structure must never wipe the payments recorded under it."""

    def test_fee_with_payments_cannot_be_deleted(self):
        FeePayment.objects.create(
            student=self.student, fee_structure=self.section_override, academic_year=self.year, term='first',
            amount_paid=150000, total_amount=150000, status='paid', due_date=date(2027, 9, 30), transaction_id='T1',
        )
        response = self.client.delete(f'/api/fee-structures/{self.section_override.id}/')

        self.assertEqual(response.status_code, 400)
        self.assertIn('1 payment is recorded', response.json()['error'])
        self.assertTrue(FeeStructure.objects.filter(pk=self.section_override.pk).exists())
        self.assertEqual(FeePayment.objects.count(), 1)

    def test_unused_fee_can_still_be_deleted(self):
        response = self.client.delete(f'/api/fee-structures/{self.generic_new.id}/')
        self.assertEqual(response.status_code, 204)

    def test_editing_the_amount_keeps_payments(self):
        FeePayment.objects.create(
            student=self.student, fee_structure=self.section_override, academic_year=self.year, term='first',
            amount_paid=50000, total_amount=150000, status='partial', due_date=date(2027, 9, 30), transaction_id='T2',
        )
        response = self.client.patch(f'/api/fee-structures/{self.section_override.id}/', {'amount': 160000}, format='json')

        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(FeePayment.objects.count(), 1)



class StudentDeleteTests(APITestCase):
    """Deleting a student takes results, fee payments and attendance with it, so it must be deliberate."""

    def setUp(self):
        from .models import Attendance, Result, Subject

        self.manager = User.objects.create_user(username='del-manager', password='pw12345!', role='management')
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.klass = Class.objects.create(name='SS 1 A', grade=10, section='A', academic_year=self.year)
        self.student_user = User.objects.create_user(username='LAZ-SS-0228', password='pw12345!', role='student')
        self.student = Student.objects.create(user=self.student_user, student_id='LAZ-SS-0228', current_class=self.klass)
        self.empty_user = User.objects.create_user(username='LAZ-SS-0300', password='pw12345!', role='student')
        self.empty = Student.objects.create(user=self.empty_user, student_id='LAZ-SS-0300', current_class=self.klass)

        subject = Subject.objects.create(name='Agricultural Science')
        Result.objects.create(student=self.student, subject=subject, academic_year=self.year, term='first', ca1_score=4)
        fee = FeeStructure.objects.create(
            academic_year=self.year, grade=10, fee_type='tuition', student_type='new', amount=100000
        )
        FeePayment.objects.create(
            student=self.student, fee_structure=fee, academic_year=self.year, term='first', amount_paid=50000,
            total_amount=100000, status='partial', due_date=date(2026, 9, 30), transaction_id='T-DEL-1',
        )
        Attendance.objects.create(student=self.student, date=date(2026, 9, 14), status='present', class_period=self.klass)
        Attendance.objects.create(student=self.student, date=date(2026, 9, 15), status='absent', class_period=self.klass)
        self.url = f'/api/students/{self.student.id}/'
        self.client.force_authenticate(user=self.manager)

    def test_impact_lists_what_would_be_deleted(self):
        response = self.client.get(self.url + 'delete-impact/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['counts'], {'results': 1, 'fee_payments': 1, 'attendance': 2})

    def test_student_with_records_is_not_deleted_without_confirmation(self):
        response = self.client.delete(self.url)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json()['needs_confirm'])
        self.assertIn('1 result, 1 fee payment, 2 attendance records', response.json()['error'])
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())

    def test_wrong_confirmation_is_refused(self):
        for wrong in ('', 'laz-ss-0228x', 'LAZ-SS-0001'):
            response = self.client.delete(self.url + f'?confirm={wrong}')
            self.assertEqual(response.status_code, 409, wrong)
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())

    def test_confirming_with_the_student_id_deletes_everything(self):
        from .models import Attendance, Result

        response = self.client.delete(self.url + '?confirm=LAZ-SS-0228')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Student.objects.filter(pk=self.student.pk).exists())
        self.assertFalse(Result.objects.exists())
        self.assertFalse(FeePayment.objects.exists())
        self.assertFalse(Attendance.objects.exists())

    def test_student_without_records_deletes_with_a_normal_confirm(self):
        response = self.client.delete(f'/api/students/{self.empty.id}/')
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Student.objects.filter(pk=self.empty.pk).exists())
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())

    def test_only_management_and_admin_can_delete(self):
        admin = User.objects.create_user(username='del-admin', password='pw12345!', role='admin')
        for who in (self.student_user, User.objects.create_user(username='p1', password='pw12345!', role='parent'),
                    User.objects.create_user(username='t1', password='pw12345!', role='staff')):
            self.client.force_authenticate(user=who)
            self.assertEqual(self.client.delete(self.url + '?confirm=LAZ-SS-0228').status_code, 403, who.role)
            self.assertEqual(self.client.get(self.url + 'delete-impact/').status_code, 403, who.role)
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())
        self.client.force_authenticate(user=admin)
        self.assertEqual(self.client.delete(self.url + '?confirm=LAZ-SS-0228').status_code, 204)


class ScoreSchemeTests(APITestCase):
    """Pre-Nursery to Nursery 2 mark 20 / 20 / no CA3 / 60; every other class 10 / 10 / 10 / 70. Both total 100."""

    def setUp(self):
        from .models import Subject

        self.manager = User.objects.create_user(username='score-manager', password='pw12345!', role='management')
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.subject = Subject.objects.create(name='Number Work')
        self.classes = {
            grade: Class.objects.create(name=name, grade=grade, section='A', academic_year=self.year)
            for grade, name in ((-3, 'Playclass'), (-2, 'Nursery 1'), (-1, 'Nursery 2'), (1, 'Primary 1'), (10, 'SS 1'))
        }
        self.students = {}
        for grade, klass in self.classes.items():
            user = User.objects.create_user(username=f'kid{grade}', password='pw12345!', role='student')
            self.students[grade] = Student.objects.create(user=user, student_id=f'KID-{grade}', current_class=klass)
        self.client.force_authenticate(user=self.manager)

    def post(self, grade, **scores):
        return self.client.post('/api/results/', {
            'student': self.students[grade].id, 'subject': self.subject.id, 'academic_year': self.year.id,
            'term': 'first', 'recorded_class': self.classes[grade].id, **scores,
        }, format='json')

    def test_limits_by_level(self):
        for grade in (-3, -2, -1):
            self.assertEqual(
                score_limits_for_grade(grade), {'ca1_score': 20, 'ca2_score': 20, 'ca3_score': 0, 'exam_score': 60}
            )
        for grade in (1, 6, 7, 10, 12):
            self.assertEqual(
                score_limits_for_grade(grade), {'ca1_score': 10, 'ca2_score': 10, 'ca3_score': 10, 'exam_score': 70}
            )
        self.assertEqual(score_limits_for_grade(None)['exam_score'], 70)

    def test_nursery_classes_accept_20_20_60_and_total_100(self):
        for grade in (-3, -2, -1):
            Result.objects.all().delete()
            response = self.post(grade, ca1_score=20, ca2_score=20, ca3_score=0, exam_score=60)
            self.assertEqual(response.status_code, 201, (grade, response.content))
            result = Result.objects.get()
            self.assertEqual((float(result.marks_obtained), float(result.total_marks), result.grade), (100.0, 100.0, 'A+'))
            self.assertEqual(response.json()['class_grade'], grade)

    def test_nursery_marks_over_the_new_limits_are_refused(self):
        for field, too_much, message in (
            ('ca1_score', 21, 'CA1 score must be between 0 and 20'),
            ('ca2_score', 21, 'CA2 score must be between 0 and 20'),
            ('exam_score', 61, 'Exam score must be between 0 and 60'),
        ):
            response = self.post(-1, **{field: too_much})
            self.assertEqual(response.status_code, 400, field)
            self.assertEqual(response.json()[field], [message])
        self.assertFalse(Result.objects.exists())

    def test_nursery_has_no_third_ca(self):
        response = self.post(-2, ca3_score=5)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['ca3_score'], ['CA3 is not used for this class'])
        self.assertEqual(self.post(-2, ca3_score=0, ca1_score=10).status_code, 201)

    def test_other_classes_keep_10_10_10_70(self):
        for grade in (1, 10):
            Result.objects.all().delete()
            self.assertEqual(self.post(grade, ca1_score=10, ca2_score=10, ca3_score=10, exam_score=70).status_code, 201)
            self.assertEqual(float(Result.objects.get().marks_obtained), 100.0)
            for field, too_much in (('ca1_score', 11), ('ca2_score', 11), ('ca3_score', 11), ('exam_score', 71)):
                self.assertEqual(self.post(grade, **{field: too_much}).status_code, 400, (grade, field))

    def test_a_nursery_mark_of_20_is_refused_for_primary_1(self):
        self.assertEqual(self.post(1, ca1_score=20).status_code, 400)

    def test_editing_uses_the_class_the_result_was_recorded_for(self):
        result_id = self.post(-1, ca1_score=15, exam_score=50).json()['id']
        ok = self.client.patch(f'/api/results/{result_id}/', {'ca2_score': 20, 'exam_score': 60}, format='json')
        self.assertEqual(ok.status_code, 200, ok.content)
        bad = self.client.patch(f'/api/results/{result_id}/', {'exam_score': 61}, format='json')
        self.assertEqual(bad.status_code, 400)

    def test_class_is_taken_from_the_students_class_when_none_is_sent(self):
        response = self.client.post('/api/results/', {
            'student': self.students[-1].id, 'subject': self.subject.id, 'academic_year': self.year.id,
            'term': 'second', 'ca1_score': 20, 'exam_score': 60,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['class_grade'], -1)

    def test_results_list_carries_the_class_level(self):
        self.post(-3, ca1_score=12)
        self.post(10, ca1_score=8)
        grades = {r['class_grade'] for r in self.client.get('/api/results/').json().get('results', [])}
        self.assertEqual(grades, {-3, 10})


class FeeChangeRecalculationTests(APITestCase):
    """When a fee is changed, payments already recorded are measured against the new one."""

    def setUp(self):
        self.manager = User.objects.create_user(username='recalc-mgr', password='pw12345!', role='management')
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.klass = Class.objects.create(name='Playclass', grade=-3, section='', academic_year=self.year)
        self.fee = FeeStructure.objects.create(
            academic_year=self.year, grade=-3, fee_type='tuition', student_type='new', amount=32500
        )
        self.paid_full = self._student('P1', 'Paid in full')
        self.paid_part = self._student('P2', 'Paid part')
        self.nothing = self._student('P3', 'Nothing yet')
        self._pay(self.paid_full, 24000, 'partial', 'T1')
        self._pay(self.paid_part, 10000, 'partial', 'T2')
        self.client.force_authenticate(user=self.manager)

    def _student(self, sid, first):
        user = User.objects.create_user(username=sid.lower(), password='pw12345!', first_name=first, role='student')
        return Student.objects.create(user=user, student_id=sid, current_class=self.klass, student_type='new')

    def _pay(self, student, amount, status, tid, term='first'):
        return FeePayment.objects.create(
            student=student, fee_structure=self.fee, academic_year=self.year, term=term,
            amount_paid=amount, total_amount=32500, status=status, due_date=date(2026, 9, 30), transaction_id=tid,
        )

    def _edit_fee(self, amount):
        return self.client.patch(f'/api/fee-structures/{self.fee.id}/', {'amount': amount}, format='json')

    def test_lowering_the_fee_marks_a_full_payer_as_paid(self):
        self.assertEqual(self._edit_fee(24000).status_code, 200)
        payment = FeePayment.objects.get(transaction_id='T1')
        self.assertEqual(payment.total_amount, 24000)
        self.assertEqual(payment.status, 'paid')
        self.assertEqual(payment.amount_paid, 24000)

    def test_part_payer_stays_part_paid_with_the_new_total(self):
        self._edit_fee(24000)
        payment = FeePayment.objects.get(transaction_id='T2')
        self.assertEqual(payment.total_amount, 24000)
        self.assertEqual(payment.status, 'partial')
        self.assertEqual(payment.amount_paid, 10000)

    def test_raising_the_fee_turns_a_paid_student_back_to_part_paid(self):
        self._edit_fee(24000)
        self._edit_fee(30000)
        payment = FeePayment.objects.get(transaction_id='T1')
        self.assertEqual(payment.total_amount, 30000)
        self.assertEqual(payment.status, 'partial')

    def test_overpayment_is_not_changed_when_the_fee_drops(self):
        FeePayment.objects.filter(transaction_id='T1').update(amount_paid=32500, status='paid')
        self._edit_fee(24000)
        payment = FeePayment.objects.get(transaction_id='T1')
        self.assertEqual(payment.amount_paid, 32500)
        self.assertEqual(payment.status, 'paid')

    def test_recalculate_fixes_payments_that_are_already_stale(self):
        FeeStructure.objects.filter(pk=self.fee.pk).update(amount=24000)  # changed behind the app's back
        response = self.client.post('/api/fee-payments/recalculate/', {}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'checked': 2, 'updated': 2})
        self.assertEqual(FeePayment.objects.get(transaction_id='T1').status, 'paid')
        # Running it again changes nothing.
        self.assertEqual(self.client.post('/api/fee-payments/recalculate/', {}, format='json').json()['updated'], 0)

    def test_results_unlock_for_a_student_who_paid_the_new_full_fee(self):
        self._edit_fee(24000)
        self.assertTrue(FeePayment.objects.filter(student=self.paid_full, term='first', status='paid').exists())

    def test_only_management_can_recalculate(self):
        self.client.force_authenticate(user=self.paid_full.user)
        self.assertEqual(self.client.post('/api/fee-payments/recalculate/', {}, format='json').status_code, 403)

    def test_a_past_session_payment_is_measured_against_its_own_fee(self):
        old_year = AcademicYear.objects.create(
            name='2025-2026', start_date=date(2025, 9, 1), end_date=date(2026, 7, 31), is_active=False
        )
        old_fee = FeeStructure.objects.create(
            academic_year=old_year, grade=-3, fee_type='tuition', student_type='new', amount=20000
        )
        FeePayment.objects.create(
            student=self.paid_full, fee_structure=old_fee, academic_year=old_year, term='first',
            amount_paid=20000, total_amount=20000, status='paid', due_date=date(2025, 9, 30), transaction_id='OLD',
        )
        self._edit_fee(24000)  # a change to this year's fee
        old = FeePayment.objects.get(transaction_id='OLD')
        self.assertEqual((old.total_amount, old.status), (20000, 'paid'))


class AttendanceDeleteDayTests(APITestCase):
    """A teacher can wipe a day marked by mistake (e.g. a Saturday), for their own class only."""

    def setUp(self):
        from .models import Attendance

        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.mine = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.other = Class.objects.create(name='JSS 2 A', grade=8, section='A', academic_year=self.year)
        teacher_user = User.objects.create_user(username='teach', password='pw12345!', role='staff')
        self.teacher = Staff.objects.create(user=teacher_user, staff_id='T1')
        self.mine.class_teacher = self.teacher
        self.mine.save()
        self.teacher_user = teacher_user
        self.saturday = date(2026, 10, 17)
        self.monday = date(2026, 10, 19)
        self.kids = []
        for n in range(3):
            u = User.objects.create_user(username=f'kid{n}', password='pw12345!', role='student')
            kid = Student.objects.create(user=u, student_id=f'K{n}', current_class=self.mine)
            self.kids.append(kid)
            for d in (self.saturday, self.monday):
                Attendance.objects.create(student=kid, date=d, status='present', class_period=self.mine, marked_by=self.teacher)
        other_user = User.objects.create_user(username='otherkid', password='pw12345!', role='student')
        self.other_kid = Student.objects.create(user=other_user, student_id='O1', current_class=self.other)
        Attendance.objects.create(student=self.other_kid, date=self.saturday, status='present', class_period=self.other)
        self.url = '/api/attendance/delete-day/'
        self.client.force_authenticate(user=teacher_user)

    def _delete(self, d, klass=None):
        return self.client.post(self.url, {'date': str(d), 'class_period': (klass or self.mine).id}, format='json')

    def test_teacher_deletes_a_day_for_their_class_only(self):
        from .models import Attendance
        response = self._delete(self.saturday)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'deleted': 3})
        self.assertFalse(Attendance.objects.filter(class_period=self.mine, date=self.saturday).exists())
        self.assertEqual(Attendance.objects.filter(class_period=self.mine, date=self.monday).count(), 3)
        self.assertEqual(Attendance.objects.filter(class_period=self.other).count(), 1)

    def test_teacher_cannot_delete_another_classes_attendance(self):
        from .models import Attendance
        response = self._delete(self.saturday, self.other)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Attendance.objects.filter(class_period=self.other).count(), 1)

    def test_management_can_delete_any_class(self):
        from .models import Attendance
        manager = User.objects.create_user(username='mgr', password='pw12345!', role='management')
        self.client.force_authenticate(user=manager)
        self.assertEqual(self._delete(self.saturday, self.other).json(), {'deleted': 1})
        self.assertFalse(Attendance.objects.filter(class_period=self.other).exists())

    def test_parent_and_student_cannot_delete(self):
        from .models import Attendance
        self.client.force_authenticate(user=self.kids[0].user)
        self.assertEqual(self._delete(self.saturday).status_code, 403)
        parent_user = User.objects.create_user(username='par', password='pw12345!', role='parent')
        from .models import Parent
        parent = Parent.objects.create(user=parent_user, parent_id='P1')
        parent.children.add(self.kids[0])
        self.client.force_authenticate(user=parent_user)
        self.assertEqual(self._delete(self.saturday).status_code, 403)
        record = Attendance.objects.filter(student=self.kids[0], date=self.saturday).first()
        self.assertEqual(self.client.delete(f'/api/attendance/{record.id}/').status_code, 403)
        self.assertEqual(Attendance.objects.filter(class_period=self.mine).count(), 6)

    def test_date_and_class_are_required(self):
        self.assertEqual(self.client.post(self.url, {}, format='json').status_code, 400)

    def test_a_day_with_no_records_deletes_nothing(self):
        self.assertEqual(self._delete(date(2026, 10, 18)).json(), {'deleted': 0})


class SeniorFeeMatchingTests(APITestCase):
    """An SS rate for 'all genders' in one department must fit a boy or girl in that department."""

    def setUp(self):
        self.manager = User.objects.create_user(username='ss-mgr', password='pw12345!', role='management')
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.ss3 = Class.objects.create(name='SS 3 A', grade=12, section='A', academic_year=self.year)
        for dept, amount in (('science', 150000), ('arts', 130000)):
            FeeStructure.objects.create(
                academic_year=self.year, grade=12, fee_type='tuition', student_type='returning',
                department=dept, amount=amount,
            )
        self.client.force_authenticate(user=self.manager)

    def _student(self, sid, gender, department, student_type='returning'):
        user = User.objects.create_user(username=sid, password='pw12345!', role='student')
        return Student.objects.create(
            user=user, student_id=sid, current_class=self.ss3, gender=gender,
            department=department, student_type=student_type,
        )

    def _pay(self, student):
        return self.client.post('/api/payments/record-manual/', {
            'student_id': student.id, 'amount': 50000, 'term': 'first',
            'academic_year_id': self.year.id, 'payment_method': 'Cash',
        }, format='json')

    def test_boy_in_science_matches_a_science_rate_for_all_genders(self):
        response = self._pay(self._student('SS3-M', 'male', 'science'))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(FeePayment.objects.get().total_amount, 150000)

    def test_girl_in_arts_gets_the_arts_rate(self):
        response = self._pay(self._student('SS3-F', 'female', 'arts'))
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(FeePayment.objects.get().total_amount, 130000)

    def test_student_with_no_department_gets_a_clear_reason(self):
        response = self._pay(self._student('SS3-X', 'male', ''))
        self.assertEqual(response.status_code, 400)
        error = response.json()['error']
        self.assertIn('2 tuition fee(s) exist for SS 3 A', error)
        self.assertIn('department not set', error)

    def test_class_with_no_fee_at_all_says_so(self):
        other = Class.objects.create(name='SS 2 A', grade=11, section='A', academic_year=self.year)
        user = User.objects.create_user(username='ss2', password='pw12345!', role='student')
        student = Student.objects.create(user=user, student_id='SS2', current_class=other, student_type='returning')
        error = self._pay(student).json()['error']
        self.assertIn('No tuition fee is set for SS 2 A', error)

    def test_more_specific_rate_still_wins(self):
        FeeStructure.objects.create(
            academic_year=self.year, grade=12, fee_type='tuition', student_type='returning',
            department='science', gender='male', amount=160000,
        )
        self._pay(self._student('SS3-S', 'male', 'science'))
        self.assertEqual(FeePayment.objects.get().total_amount, 160000)


class ListQueryCountTests(APITestCase):
    """Lists the Finance and Students pages load must not cost extra queries per row."""

    def setUp(self):
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.fee = FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='new', amount=50000
        )
        self.manager = User.objects.create_user(username='perf-mgr', password='pw12345!', role='management')
        self.client.force_authenticate(user=self.manager)
        self.n = 0

    def _add(self, count):
        for _ in range(count):
            self.n += 1
            user = User.objects.create_user(username=f'perf{self.n}', password='pw12345!', role='student')
            student = Student.objects.create(user=user, student_id=f'P{self.n}', current_class=self.klass)
            FeePayment.objects.create(
                student=student, fee_structure=self.fee, academic_year=self.year, term='first',
                amount_paid=10000, total_amount=50000, status='partial', due_date=date(2026, 9, 30),
                transaction_id=f'PT{self.n}',
            )

    def _queries(self, url):
        from core.models import Parent
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return len(ctx)

    def test_fee_payments_list_does_not_grow_with_rows(self):
        self._add(3)
        small = self._queries('/api/fee-payments/')
        self._add(20)
        self.assertEqual(self._queries('/api/fee-payments/'), small)

    def test_students_list_does_not_grow_with_rows(self):
        self._add(3)
        small = self._queries('/api/students/')
        self._add(20)
        self.assertEqual(self._queries('/api/students/'), small)

    def test_staff_list_does_not_grow_with_rows(self):
        def staff(n):
            user = User.objects.create_user(username=f'st{n}', password='pw12345!', role='staff')
            Staff.objects.create(user=user, staff_id=f'S{n}')
        for n in range(3):
            staff(n)
        small = self._queries('/api/staff/')
        for n in range(3, 15):
            staff(n)
        self.assertEqual(self._queries('/api/staff/'), small)

    def test_pages_hold_up_to_200_rows(self):
        self._add(25)
        data = self.client.get('/api/fee-payments/').json()
        self.assertEqual(len(data['results']), 25)
        self.assertIsNone(data['next'])


class CashierDeskTests(APITestCase):
    """The cashier (a staff member with the Cashier designation) runs the fee desk, and nothing else."""

    def setUp(self):
        from .models import PaymentEntry
        self.PaymentEntry = PaymentEntry
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.fee = FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='new', amount=50000
        )
        self.cashier_user = User.objects.create_user(
            username='cash', password='pw12345!', first_name='Cathy', last_name='Cashier', role='staff'
        )
        Staff.objects.create(user=self.cashier_user, staff_id='C1', designation='cashier')
        self.teacher_user = User.objects.create_user(username='tea', password='pw12345!', role='staff')
        Staff.objects.create(user=self.teacher_user, staff_id='T1', designation='teacher')
        self.manager = User.objects.create_user(username='mgr', password='pw12345!', role='management')
        self.amina = self._student('S1', 'Amina')
        self.bello = self._student('S2', 'Bello')
        self.client.force_authenticate(user=self.cashier_user)

    def _student(self, sid, name):
        user = User.objects.create_user(username=sid.lower(), password='pw12345!', first_name=name, role='student')
        return Student.objects.create(user=user, student_id=sid, current_class=self.klass, student_type='new')

    def _pay(self, student, amount, method='Cash', term='first'):
        return self.client.post('/api/payments/record-manual/', {
            'student_id': student.id, 'amount': amount, 'term': term, 'payment_method': method,
        }, format='json')

    def test_cashier_records_a_payment_and_it_is_logged_with_their_name(self):
        response = self._pay(self.amina, 20000)
        self.assertEqual(response.status_code, 201, response.content)
        entry = self.PaymentEntry.objects.get()
        self.assertEqual((entry.amount, entry.method, entry.recorded_by), (20000, 'Cash', self.cashier_user))
        self.assertTrue(entry.receipt_number.startswith('RCP-'))

    def test_a_second_part_payment_is_a_second_entry_and_the_total_still_adds_up(self):
        self._pay(self.amina, 20000)
        self._pay(self.amina, 30000, method='Transfer')
        payment = FeePayment.objects.get()
        self.assertEqual((payment.amount_paid, payment.status), (50000, 'paid'))
        self.assertEqual(self.PaymentEntry.objects.count(), 2)
        self.assertEqual(sorted(e.amount for e in self.PaymentEntry.objects.all()), [20000, 30000])

    def test_paying_more_than_the_balance_is_refused(self):
        response = self._pay(self.amina, 60000)  # fee is 50,000
        self.assertEqual(response.status_code, 400)
        self.assertIn('balance is ₦50,000.00', response.json()['error'])
        self.assertFalse(self.PaymentEntry.objects.exists())
        self._pay(self.amina, 30000)
        self.assertEqual(self._pay(self.amina, 30000).status_code, 400)  # only 20,000 left
        self.assertEqual(self._pay(self.amina, 20000).status_code, 200)

    def test_teacher_parent_and_student_cannot_record_payments(self):
        for user in (self.teacher_user, self.amina.user):
            self.client.force_authenticate(user=user)
            self.assertEqual(self._pay(self.amina, 1000).status_code, 403, user.username)
        self.assertFalse(FeePayment.objects.exists())

    def test_management_still_records_payments(self):
        self.client.force_authenticate(user=self.manager)
        self.assertEqual(self._pay(self.amina, 5000).status_code, 201)
        self.assertEqual(self.PaymentEntry.objects.get().recorded_by, self.manager)

    def test_cashier_can_read_all_payments_and_search_students_but_not_change_them(self):
        self._pay(self.amina, 20000)
        self._pay(self.bello, 10000)
        payments = self.client.get('/api/fee-payments/').json()['results']
        self.assertEqual(len(payments), 2)
        found = self.client.get('/api/students/', {'search': 'Bello'}).json()['results']
        self.assertEqual([s['student_id'] for s in found], ['S2'])
        by_class = self.client.get('/api/students/', {'class_id': self.klass.id}).json()['results']
        self.assertEqual(len(by_class), 2)
        payment = FeePayment.objects.first()
        self.assertEqual(self.client.get(f'/api/fee-payments/{payment.id}/').status_code, 200)
        self.assertEqual(self.client.delete(f'/api/fee-payments/{payment.id}/').status_code, 403)
        self.assertEqual(self.client.patch(f'/api/fee-payments/{payment.id}/', {'amount_paid': 1}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(f'/api/students/{self.amina.id}/').status_code, 403)
        self.assertEqual(self.client.patch(f'/api/students/{self.amina.id}/', {'gender': 'male'}, format='json').status_code, 403)

    def test_cashier_can_view_but_not_change_fee_structures(self):
        listed = self.client.get('/api/fee-structures/')
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()), 1)
        self.assertEqual(self.client.post('/api/fee-structures/', {
            'academic_year': self.year.id, 'grade': 8, 'fee_type': 'tuition', 'student_type': 'new', 'amount': 60000,
        }, format='json').status_code, 403)
        self.assertEqual(self.client.patch(f'/api/fee-structures/{self.fee.id}/', {'amount': 1}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(f'/api/fee-structures/{self.fee.id}/').status_code, 403)
        self.fee.refresh_from_db()
        self.assertEqual(self.fee.amount, 50000)

    def test_cashier_has_the_rest_of_the_finance_page(self):
        """Stats, recalculate and recording payments work like management's; results stay out of the stats."""
        self.assertEqual(self.client.post('/api/fee-payments/recalculate/', {}, format='json').status_code, 200)
        stats = self.client.get('/api/dashboard/stats/').json()
        self.assertIn('total_revenue', stats)
        self.assertEqual((stats['top_performers'], stats['recent_results']), ([], []))

    def test_teacher_cannot_use_finance_page_endpoints(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self.client.post('/api/fee-structures/', {}, format='json').status_code, 403)
        self.assertEqual(self.client.post('/api/fee-payments/recalculate/', {}, format='json').status_code, 403)
        self.assertNotIn('total_revenue', self.client.get('/api/dashboard/stats/').json())

    def test_a_plain_teacher_still_sees_only_their_own_class(self):
        self._pay(self.amina, 20000)
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self.client.get('/api/students/').json()['results'], [])
        self.assertEqual(self.client.get('/api/fee-payments/').json()['results'], [])

    def test_cashier_cannot_see_salaries_or_other_classes_results(self):
        self.assertEqual(self.client.get('/api/staff-salaries/').status_code, 403)
        self.assertEqual(self.client.get('/api/results/').json()['results'], [])

    def test_summary_totals_by_day_method_week_month_and_session(self):
        from datetime import datetime, timedelta
        self._pay(self.amina, 20000, method='Cash')
        self._pay(self.bello, 10000, method='Transfer')
        self._pay(self.bello, 5000, method='cash')
        yesterday = timezone.now() - timedelta(days=1)
        first = self.PaymentEntry.objects.order_by('id').first()
        self.PaymentEntry.objects.filter(pk=first.pk).update(created_at=yesterday)
        from .views import school_today, SCHOOL_TZ
        today = school_today()
        data = self.client.get('/api/fees/cashier-summary/').json()
        self.assertEqual(data['date'], today.isoformat())
        self.assertEqual(data['day']['total'], 15000.0)
        self.assertEqual(data['day']['count'], 2)
        methods = {m['method']: m['total'] for m in data['day']['by_method']}
        self.assertEqual(methods, {'Transfer': 10000.0, 'cash': 5000.0})
        self.assertEqual(data['session']['total'], 35000.0)
        self.assertEqual(data['session']['by_term']['first'], 35000.0)
        self.assertEqual(len(data['entries']), 2)
        self.assertGreaterEqual(data['month_total'], 15000.0)
        past = self.client.get('/api/fees/cashier-summary/', {'date': yesterday.astimezone(SCHOOL_TZ).date().isoformat()}).json()
        self.assertEqual(past['day']['total'], 20000.0)

    def test_summary_rejects_a_bad_date_and_outsiders(self):
        self.assertEqual(self.client.get('/api/fees/cashier-summary/', {'date': 'yesterday'}).status_code, 400)
        for user in (self.teacher_user, self.amina.user):
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.get('/api/fees/cashier-summary/').status_code, 403)
        self.client.force_authenticate(user=self.manager)
        self.assertEqual(self.client.get('/api/fees/cashier-summary/').status_code, 200)

    def test_receipt_shows_the_balance_after_that_payment(self):
        self._pay(self.amina, 20000)
        self._pay(self.amina, 10000)
        first, second = self.PaymentEntry.objects.order_by('id')
        one = self.client.get(f'/api/fees/receipts/{first.id}/').json()
        two = self.client.get(f'/api/fees/receipts/{second.id}/').json()
        self.assertEqual((one['amount'], one['paid_to_date'], one['balance']), ('20000.00', 20000, 30000))
        self.assertEqual((two['amount'], two['paid_to_date'], two['balance']), ('10000.00', 30000, 20000))
        self.assertEqual(two['student_name'], 'Amina')
        self.assertEqual(two['recorded_by_name'], 'Cathy Cashier')
        self.assertEqual(self.client.get('/api/fees/receipts/999999/').status_code, 404)
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self.client.get(f'/api/fees/receipts/{first.id}/').status_code, 403)

    def test_recalculating_fees_does_not_log_money(self):
        from .views import refresh_payment_totals
        self._pay(self.amina, 20000)
        FeeStructure.objects.filter(pk=self.fee.pk).update(amount=40000)
        refresh_payment_totals(FeePayment.objects.all())
        self.assertEqual(self.PaymentEntry.objects.count(), 1)

    def test_backfill_creates_one_entry_per_existing_payment(self):
        import importlib
        from django.apps import apps
        self._pay(self.amina, 20000)
        self._pay(self.bello, 10000)
        self.PaymentEntry.objects.all().delete()
        migration = importlib.import_module('core.migrations.0023_payment_entry_ledger')
        migration.backfill_entries(apps, None)
        self.assertEqual(sorted(e.amount for e in self.PaymentEntry.objects.all()), [10000, 20000])


class SchoolDayBoundaryTests(APITestCase):
    """A payment at 00:30 in Nigeria (23:30 UTC the day before) belongs to the Nigerian day."""

    def test_midnight_boundary_uses_nigerian_time(self):
        from datetime import datetime, timezone as dt_tz
        from .views import _day_bounds
        start, end = _day_bounds(date(2026, 12, 2))
        self.assertEqual(start.astimezone(dt_tz.utc), datetime(2026, 12, 1, 23, 0, tzinfo=dt_tz.utc))
        self.assertEqual(end.astimezone(dt_tz.utc), datetime(2026, 12, 2, 23, 0, tzinfo=dt_tz.utc))


class PaymentEntryWithoutDatabaseConstraintsTests(APITestCase):
    """The ledger has no DB-level foreign keys (the school's MySQL refused them), so Django must still clean up."""

    def setUp(self):
        from .models import PaymentEntry
        self.PaymentEntry = PaymentEntry
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        fee = FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='new', amount=50000
        )
        user = User.objects.create_user(username='kid', password='pw12345!', role='student')
        self.student = Student.objects.create(user=user, student_id='K1', current_class=klass)
        self.cashier = User.objects.create_user(username='cashx', password='pw12345!', role='staff')
        self.payment = FeePayment(
            student=self.student, fee_structure=fee, academic_year=self.year, term='first',
            amount_paid=10000, total_amount=50000, status='partial', due_date=date(2026, 9, 30), transaction_id='X1',
        )
        self.payment._recorded_by = self.cashier
        self.payment.save()

    def test_deleting_a_payment_deletes_its_entries(self):
        self.assertEqual(self.PaymentEntry.objects.count(), 1)
        self.payment.delete()
        self.assertEqual(self.PaymentEntry.objects.count(), 0)

    def test_deleting_a_student_deletes_payment_entries(self):
        self.student.delete()
        self.assertEqual(self.PaymentEntry.objects.count(), 0)

    def test_deleting_the_cashier_keeps_the_entry(self):
        self.cashier.delete()
        entry = self.PaymentEntry.objects.get()
        self.assertIsNone(entry.recorded_by)


class AttendanceSummaryTests(APITestCase):
    """Report-card attendance: days present/absent per student for one session."""

    def setUp(self):
        from .models import Attendance
        self.Attendance = Attendance
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.old_year = AcademicYear.objects.create(
            name='2025-2026', start_date=date(2025, 9, 1), end_date=date(2026, 7, 31), is_active=False
        )
        self.klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.other = Class.objects.create(name='JSS 2 A', grade=8, section='A', academic_year=self.year)
        tu = User.objects.create_user(username='teach', password='pw12345!', role='staff')
        teacher = Staff.objects.create(user=tu, staff_id='T1')
        self.klass.class_teacher = teacher
        self.klass.save()
        self.teacher_user = tu
        self.manager = User.objects.create_user(username='mgr', password='pw12345!', role='management')
        self.amina = self._student('S1', self.klass)
        self.bello = self._student('S2', self.klass)
        self.efe = self._student('S3', self.other)
        # Amina: 3 present, 1 late, 1 absent, 1 excused in this session + 1 present last session
        for day, status in [(14, 'present'), (15, 'present'), (16, 'present'), (17, 'late'), (18, 'absent'), (21, 'excused')]:
            self.Attendance.objects.create(student=self.amina, date=date(2026, 9, day), status=status, class_period=self.klass)
        self.Attendance.objects.create(student=self.amina, date=date(2026, 3, 2), status='present', class_period=self.klass)
        self.Attendance.objects.create(student=self.bello, date=date(2026, 9, 14), status='absent', class_period=self.klass)
        self.Attendance.objects.create(student=self.efe, date=date(2026, 9, 14), status='present', class_period=self.other)

    def _student(self, sid, klass):
        user = User.objects.create_user(username=sid.lower(), password='pw12345!', role='student')
        return Student.objects.create(user=user, student_id=sid, current_class=klass)

    def _summary(self, **params):
        response = self.client.get('/api/attendance/summary/', params)
        self.assertEqual(response.status_code, 200, response.content)
        return {row['student']: row for row in response.json()['students']}

    def test_counts_present_with_late_and_absent_with_excused(self):
        self.client.force_authenticate(user=self.manager)
        amina = self._summary()[self.amina.id]
        self.assertEqual((amina['present'], amina['absent'], amina['total_days'], amina['percentage']), (4, 2, 6, 67))

    def test_only_the_chosen_session_is_counted(self):
        self.client.force_authenticate(user=self.manager)
        self.assertEqual(self._summary()[self.amina.id]['total_days'], 6)  # the March 2026 day belongs to the old session
        old = self._summary(academic_year=self.old_year.id)
        self.assertEqual(old[self.amina.id]['total_days'], 1)
        self.assertNotIn(self.bello.id, old)

    def test_filter_by_class_and_student(self):
        self.client.force_authenticate(user=self.manager)
        self.assertEqual(set(self._summary(class_id=self.klass.id)), {self.amina.id, self.bello.id})
        self.assertEqual(set(self._summary(student=self.efe.id)), {self.efe.id})

    def test_scoping_by_role(self):
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(set(self._summary()), {self.amina.id, self.bello.id})  # own class only
        self.client.force_authenticate(user=self.amina.user)
        self.assertEqual(set(self._summary()), {self.amina.id})
        from .models import Parent
        parent_user = User.objects.create_user(username='par', password='pw12345!', role='parent')
        parent = Parent.objects.create(user=parent_user, parent_id='P1')
        parent.children.add(self.bello)
        self.client.force_authenticate(user=parent_user)
        self.assertEqual(set(self._summary()), {self.bello.id})

    def test_no_session_is_a_clear_error(self):
        AcademicYear.objects.update(is_active=False)
        self.client.force_authenticate(user=self.manager)
        self.assertEqual(self.client.get('/api/attendance/summary/').status_code, 400)

    def test_query_count_does_not_grow_with_students(self):
        from core.models import Parent
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.client.force_authenticate(user=self.manager)
        with CaptureQueriesContext(connection) as small:
            self.client.get('/api/attendance/summary/')
        for n in range(20):
            kid = self._student(f'X{n}', self.klass)
            self.Attendance.objects.create(student=kid, date=date(2026, 9, 14), status='present', class_period=self.klass)
        with CaptureQueriesContext(connection) as big:
            self.client.get('/api/attendance/summary/')
        self.assertEqual(len(big), len(small))


class NextTermFeeTests(APITestCase):
    """The report card's 'Next term' box: fee, resumption date and where to pay."""

    def setUp(self):
        self.y1 = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True,
            second_term_resumes=date(2027, 1, 11), third_term_resumes=date(2027, 4, 19),
        )
        self.y2 = AcademicYear.objects.create(
            name='2027-2028', start_date=date(2027, 9, 1), end_date=date(2028, 7, 31),
            first_term_resumes=date(2027, 9, 13),
        )
        self.jss1 = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.y1)
        self.jss2_next = Class.objects.create(name='JSS 2 A', grade=8, section='A', academic_year=self.y2)
        self.ss3 = Class.objects.create(name='SS 3 A', grade=12, section='A', academic_year=self.y1)
        self.nursery2 = Class.objects.create(name='Nursery 2', grade=-1, section='', academic_year=self.y1)
        self.primary1_next = Class.objects.create(name='Primary 1', grade=1, section='', academic_year=self.y2)
        FeeStructure.objects.create(academic_year=self.y1, grade=7, fee_type='tuition', student_type='new', amount=50000)
        FeeStructure.objects.create(academic_year=self.y1, grade=12, fee_type='tuition', student_type='new', amount=90000)
        FeeStructure.objects.create(academic_year=self.y1, grade=-1, fee_type='tuition', student_type='new', amount=20000)
        FeeStructure.objects.create(academic_year=self.y2, grade=8, fee_type='tuition', student_type='returning', amount=70000)
        FeeStructure.objects.create(academic_year=self.y2, grade=1, fee_type='tuition', student_type='returning', amount=40000)
        teacher_user = User.objects.create_user(username='teach', password='pw12345!', role='staff')
        teacher = Staff.objects.create(user=teacher_user, staff_id='T1')
        self.jss1.class_teacher = teacher
        self.jss1.save()
        self.teacher_user = teacher_user
        other_user = User.objects.create_user(username='teach2', password='pw12345!', role='staff')
        Staff.objects.create(user=other_user, staff_id='T2')
        self.other_teacher = other_user
        self.manager = User.objects.create_user(username='mgr', password='pw12345!', role='management')
        self.amina = self._student('S1', self.jss1)
        self.bello = self._student('S2', self.jss1)
        self.senior = self._student('S3', self.ss3)
        self.tiny = self._student('S4', self.nursery2)
        self.client.force_authenticate(user=self.manager)

    def _student(self, sid, klass):
        user = User.objects.create_user(username=sid.lower(), password='pw12345!', role='student')
        return Student.objects.create(user=user, student_id=sid, current_class=klass, student_type='new')

    def _info(self, **params):
        response = self.client.get('/api/fees/next-term/', params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_first_term_card_shows_second_term_fee_and_date(self):
        data = self._info(term='first', student=self.amina.id)
        self.assertEqual((data['next_term_label'], data['resumption_date']), ('Second Term', '2027-01-11'))
        self.assertEqual(data['students'][str(self.amina.id)]['fee'], 50000.0)
        self.assertIsNone(data['next_session'])

    def test_second_term_card_shows_third_term_date(self):
        data = self._info(term='second', student=self.amina.id)
        self.assertEqual((data['next_term_label'], data['resumption_date']), ('Third Term', '2027-04-19'))

    def test_third_term_card_uses_next_session_and_next_class(self):
        data = self._info(term='third', student=self.amina.id)
        self.assertEqual((data['next_term_label'], data['next_session'], data['resumption_date']),
                         ('First Term', '2027-2028', '2027-09-13'))
        info = data['students'][str(self.amina.id)]
        self.assertEqual((info['fee'], info['class_name'], info['graduating']), (70000.0, 'JSS 2 A', False))

    def test_nursery_two_moves_to_primary_one_not_grade_zero(self):
        info = self._info(term='third', student=self.tiny.id)['students'][str(self.tiny.id)]
        self.assertEqual((info['class_name'], info['fee']), ('Primary 1', 40000.0))

    def test_final_class_is_graduating_with_no_fee(self):
        info = self._info(term='third', student=self.senior.id)['students'][str(self.senior.id)]
        self.assertEqual((info['graduating'], info['fee']), (True, None))

    def test_no_next_session_or_no_fee_is_to_be_announced(self):
        FeeStructure.objects.filter(academic_year=self.y2, grade=8).delete()
        self.assertIsNone(self._info(term='third', student=self.amina.id)['students'][str(self.amina.id)]['fee'])
        self.y2.delete()
        data = self._info(term='third', student=self.amina.id)
        self.assertEqual((data['next_session'], data['resumption_date']), (None, None))
        self.assertIsNone(data['students'][str(self.amina.id)]['fee'])

    def test_whole_class_in_one_call(self):
        data = self._info(term='first', class_id=self.jss1.id)
        self.assertEqual(set(data['students']), {str(self.amina.id), str(self.bello.id)})

    def test_who_may_ask(self):
        self.client.force_authenticate(user=self.amina.user)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'student': self.amina.id}).status_code, 200)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'student': self.bello.id}).status_code, 403)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'class_id': self.jss1.id}).status_code, 403)
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'class_id': self.jss1.id}).status_code, 200)
        self.client.force_authenticate(user=self.other_teacher)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'class_id': self.jss1.id}).status_code, 403)
        from .models import Parent
        parent_user = User.objects.create_user(username='par', password='pw12345!', role='parent')
        parent = Parent.objects.create(user=parent_user, parent_id='P1')
        parent.children.add(self.bello)
        self.client.force_authenticate(user=parent_user)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'student': self.bello.id}).status_code, 200)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'student': self.amina.id}).status_code, 403)

    def test_bad_requests(self):
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'fourth', 'student': 1}).status_code, 400)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first'}).status_code, 400)
        self.assertEqual(self.client.get('/api/fees/next-term/', {'term': 'first', 'student': 99999}).status_code, 404)

    def test_resumption_dates_can_be_saved_and_cleared(self):
        response = self.client.patch(f'/api/academic-years/{self.y1.id}/', {
            'second_term_resumes': '2027-01-18',
        }, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        self.y1.refresh_from_db()
        self.assertEqual(str(self.y1.second_term_resumes), '2027-01-18')
        cleared = self.client.patch(f'/api/academic-years/{self.y1.id}/', {'second_term_resumes': None}, format='json')
        self.assertEqual(cleared.status_code, 200)
        self.y1.refresh_from_db()
        self.assertIsNone(self.y1.second_term_resumes)


class ResultsListFilterTests(APITestCase):
    """The results list can be narrowed on the server, and costs the same however many results come back."""

    def setUp(self):
        self.year = AcademicYear.objects.create(
            name='2026-2027', start_date=date(2026, 9, 1), end_date=date(2027, 7, 31), is_active=True
        )
        self.other_year = AcademicYear.objects.create(
            name='2025-2026', start_date=date(2025, 9, 1), end_date=date(2026, 7, 31)
        )
        self.klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.other = Class.objects.create(name='JSS 2 A', grade=8, section='A', academic_year=self.year)
        from .models import Subject
        self.maths = Subject.objects.create(name='Mathematics')
        self.english = Subject.objects.create(name='English')
        self.fee = FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='new', amount=50000
        )
        self.manager = User.objects.create_user(username='mgr', password='pw12345!', role='management')
        self.client.force_authenticate(user=self.manager)
        self.n = 0

    def _student(self, klass):
        self.n += 1
        user = User.objects.create_user(username=f'rs{self.n}', password='pw12345!', first_name=f'Kid{self.n}', role='student')
        return Student.objects.create(user=user, student_id=f'R{self.n}', current_class=klass)

    def _result(self, student, subject, term='first', year=None, recorded=None):
        return Result.objects.create(
            student=student, subject=subject, academic_year=year or self.year, term=term,
            recorded_class=recorded, ca1_score=5, ca2_score=5, ca3_score=5, exam_score=40,
        )

    def _pay(self, student, term='first'):
        FeePayment.objects.create(
            student=student, fee_structure=self.fee, academic_year=self.year, term=term,
            amount_paid=50000, total_amount=50000, status='paid', due_date=date(2026, 9, 30),
            transaction_id=f'RT{student.id}{term}',
        )

    def _list(self, **params):
        response = self.client.get('/api/results/', params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['results']

    def test_filters_by_class_term_year_and_subject(self):
        a, b = self._student(self.klass), self._student(self.other)
        self._result(a, self.maths, 'first', recorded=self.klass)
        self._result(a, self.maths, 'second', recorded=self.klass)
        self._result(a, self.english, 'first', recorded=self.klass)
        self._result(a, self.maths, 'first', year=self.other_year, recorded=self.klass)
        self._result(b, self.maths, 'first', recorded=self.other)
        self.assertEqual(len(self._list()), 5)
        self.assertEqual(len(self._list(class_id=self.klass.id)), 4)
        self.assertEqual(len(self._list(class_id=self.klass.id, term='first', academic_year=self.year.id)), 2)
        self.assertEqual(len(self._list(class_id=self.klass.id, term='first', academic_year=self.year.id, subject=self.english.id)), 1)
        self.assertEqual(len(self._list(class_id=self.other.id)), 1)

    def test_class_filter_falls_back_to_the_students_current_class(self):
        a = self._student(self.klass)
        self._result(a, self.maths, 'first', recorded=None)  # no class recorded
        self.assertEqual(len(self._list(class_id=self.klass.id)), 1)
        self.assertEqual(self._list(class_id=self.klass.id)[0]['class_id'], str(self.klass.id))
        self.assertEqual(len(self._list(class_id=self.other.id)), 0)

    def test_payment_status_is_right_per_student_and_term(self):
        a, b = self._student(self.klass), self._student(self.klass)
        self._pay(a, 'first')
        for student in (a, b):
            self._result(student, self.maths, 'first', recorded=self.klass)
            self._result(student, self.maths, 'second', recorded=self.klass)
        rows = {(r['student'], r['term']): r['payment_status'] for r in self._list()}
        self.assertEqual(rows, {
            (a.id, 'first'): True, (a.id, 'second'): False, (b.id, 'first'): False, (b.id, 'second'): False,
        })

    def test_query_count_does_not_grow_with_results(self):
        from core.models import Parent
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for _ in range(3):
            student = self._student(self.klass)
            self._result(student, self.maths, recorded=self.klass)
        with CaptureQueriesContext(connection) as small:
            self._list(class_id=self.klass.id)
        for _ in range(25):
            student = self._student(self.klass)
            self._pay(student)
            self._result(student, self.maths, recorded=self.klass)
            self._result(student, self.english, recorded=self.klass)
        with CaptureQueriesContext(connection) as big:
            rows = self._list(class_id=self.klass.id)
        self.assertEqual(len(rows), 53)
        self.assertEqual(len(big), len(small))

    def test_other_roles_still_see_only_their_own_results(self):
        self.year.first_term_visible = True  # a hidden term is not shown to students
        self.year.save()
        a, b = self._student(self.klass), self._student(self.klass)
        self._result(a, self.maths, recorded=self.klass)
        self._result(b, self.maths, recorded=self.klass)
        self.client.force_authenticate(user=a.user)
        self.assertEqual([r['student'] for r in self._list(class_id=self.klass.id)], [a.id])


class ParentListQueryCountTests(APITestCase):
    def test_parent_list_query_count_is_constant(self):
        from core.models import Parent
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from rest_framework.test import APIClient
        admin = User.objects.create_user(username='pladmin', password='x', role='admin')
        year = AcademicYear.objects.create(name='2031-2032', start_date=date(2031, 9, 1), end_date=date(2032, 7, 31), is_active=True)
        klass = Class.objects.create(name='JSS 1', grade=7, section='A', academic_year=year)
        for i in range(6):
            pu = User.objects.create_user(username=f'plp{i}', password='x', role='parent')
            parent = Parent.objects.create(user=pu, parent_id=f'PLP{i}')
            for j in range(2):
                su = User.objects.create_user(username=f'pls{i}{j}', password='x', role='student')
                st = Student.objects.create(user=su, student_id=f'PLS{i}{j}', current_class=klass)
                parent.children.add(st)
        c = APIClient(HTTP_HOST='localhost')
        c.force_authenticate(admin)
        with CaptureQueriesContext(connection) as ctx:
            r = c.get('/api/parents/')
        self.assertEqual(r.status_code, 200)
        rows = r.data['results'] if isinstance(r.data, dict) else r.data
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]['children_count'], 2)
        self.assertLessEqual(len(ctx), 6)


class ReportSignatoryTests(APITestCase):
    def setUp(self):
        from datetime import date
        self.year = AcademicYear.objects.create(name='2033-2034', start_date=date(2033, 9, 1), end_date=date(2034, 7, 31), is_active=True)
        self.primary = Class.objects.create(name='Primary 3', grade=3, section='A', academic_year=self.year)
        self.senior = Class.objects.create(name='SS 1', grade=10, section='A', academic_year=self.year)
        self.admin = User.objects.create_user(username='sg_admin', password='x', role='admin')
        self.staff = {}
        for key, designation in [('t1', 'teacher'), ('t2', 'teacher'), ('t3', 'teacher'), ('head', 'head_teacher'), ('principal', 'principal')]:
            u = User.objects.create_user(username=f'sg_{key}', password='x', role='staff', first_name=key.upper(), last_name='Staff')
            self.staff[key] = Staff.objects.create(user=u, staff_id=f'SG-{key}', designation=designation)
        self.client.force_authenticate(self.admin)

    def assign(self, key, klass):
        return self.client.post(f'/api/staff/{self.staff[key].id}/assign-class/', {'class_id': klass.id}, format='json')

    def test_assigning_a_class_teacher_sets_the_class(self):
        self.assertEqual(self.assign('t1', self.senior).status_code, 200)
        self.senior.refresh_from_db()
        self.assertEqual(self.senior.class_teacher_id, self.staff['t1'].id)

    def png(self):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGBA', (900, 400), (0, 0, 0, 0)).save(buf, format='PNG')
        buf.seek(0)
        buf.name = 'sig.png'
        return buf

    def test_signature_upload_and_signatories_by_section(self):
        import tempfile
        from datetime import date
        from django.test import override_settings
        with override_settings(MEDIA_ROOT=tempfile.mkdtemp()):
            for key in ('t1', 't2', 'head', 'principal'):
                r = self.client.post(f'/api/staff/{self.staff[key].id}/signature/', {'signature': self.png()}, format='multipart')
                self.assertEqual(r.status_code, 200, r.data)
                self.assertTrue(r.data['has_signature'])
            self.assign('t1', self.primary)
            low = self.client.get('/api/report-signatories/', {'class_id': self.primary.id}).data
            self.assertEqual([t['name'] for t in low['class_teachers']], ['T1 Staff'])
            self.assertTrue(all(t['signature'].startswith('data:image/png;base64,') for t in low['class_teachers']))
            self.assertEqual((low['head']['title'], low['head']['name']), ('Headmaster', 'HEAD Staff'))
            high = self.client.get('/api/report-signatories/', {'class_id': self.senior.id}).data
            self.assertEqual((high['head']['title'], high['head']['name']), ('Principal', 'PRINCIPAL Staff'))
            self.assertEqual(high['class_teachers'], [])
            self.assertIsNone(high['report_date'])
            self.year.second_term_report_date = date(2034, 1, 5)
            self.year.save()
            dated = self.client.get('/api/report-signatories/', {'class_id': self.senior.id, 'term': 'second'}).data
            self.assertEqual(dated['report_date'], '2034-01-05')
            self.assertEqual(self.client.delete(f"/api/staff/{self.staff['t1'].id}/signature/").data['has_signature'], False)

    def test_white_paper_background_becomes_transparent(self):
        import io
        import tempfile
        from django.test import override_settings
        from PIL import Image, ImageDraw
        img = Image.new('RGB', (300, 120), 'white')
        ImageDraw.Draw(img).line([(10, 100), (290, 20)], fill=(10, 10, 120), width=6)
        buf = io.BytesIO()
        img.save(buf, format='JPEG')
        buf.seek(0)
        buf.name = 'scan.jpg'
        with override_settings(MEDIA_ROOT=tempfile.mkdtemp()):
            self.assertEqual(self.client.post(f"/api/staff/{self.staff['t1'].id}/signature/", {'signature': buf}, format='multipart').status_code, 200)
            self.staff['t1'].refresh_from_db()
            out = Image.open(self.staff['t1'].signature.path).convert('RGBA')
            self.assertEqual(out.getpixel((2, 2))[3], 0)          # paper: transparent
            self.assertGreater(out.getpixel((150, 60))[3], 150)   # ink: kept

    def test_bad_upload_is_refused_and_other_staff_cannot_upload(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        bad = SimpleUploadedFile('x.png', b'not an image', content_type='image/png')
        self.assertEqual(self.client.post(f"/api/staff/{self.staff['t1'].id}/signature/", {'signature': bad}, format='multipart').status_code, 400)
        self.client.force_authenticate(self.staff['t2'].user)
        self.assertEqual(self.client.post(f"/api/staff/{self.staff['t1'].id}/signature/", {'signature': self.png()}, format='multipart').status_code, 404)


class ResultsVisibilityTests(APITestCase):
    """Terms hidden in Results Visibility stay hidden from students and parents on every screen."""

    def setUp(self):
        from .models import Subject, Parent
        self.year = AcademicYear.objects.create(
            name='2034-2035', start_date=date(2034, 9, 1), end_date=date(2035, 7, 31), is_active=True,
            first_term_visible=False, second_term_visible=True,
        )
        self.old_year = AcademicYear.objects.create(
            name='2033-2034', start_date=date(2033, 9, 1), end_date=date(2034, 7, 31), is_active=False
        )
        self.klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.maths = Subject.objects.create(name='Mathematics')
        su = User.objects.create_user(username='vis_student', password='pw12345!', role='student')
        self.student = Student.objects.create(user=su, student_id='VIS1', current_class=self.klass)
        pu = User.objects.create_user(username='vis_parent', password='pw12345!', role='parent')
        self.parent = Parent.objects.create(user=pu, parent_id='VISP1')
        self.parent.children.add(self.student)
        self.manager = User.objects.create_user(username='vis_mgr', password='pw12345!', role='management')
        for term, year in (('first', self.year), ('second', self.year), ('first', self.old_year)):
            Result.objects.create(
                student=self.student, subject=self.maths, academic_year=year, term=term,
                ca1_score=5, ca2_score=5, ca3_score=5, exam_score=40,
            )

    def _terms(self, user):
        self.client.force_authenticate(user=user)
        rows = self.client.get('/api/results/').data['results']
        return sorted((r['term'], r['academic_year']) for r in rows)

    def test_hidden_term_is_not_returned_to_students_or_parents(self):
        expected = [('first', self.old_year.id), ('second', self.year.id)]
        self.assertEqual(self._terms(self.student.user), expected)
        self.assertEqual(self._terms(self.parent.user), expected)

    def test_management_still_sees_everything(self):
        self.assertEqual(len(self._terms(self.manager)), 3)

    def test_turning_a_term_on_shows_it(self):
        self.year.first_term_visible = True
        self.year.save()
        self.assertEqual(len(self._terms(self.parent.user)), 3)

    def test_rankings_for_a_hidden_term_are_refused_for_students_and_parents(self):
        params = {'class_id': self.klass.id, 'term': 'first', 'academic_year': self.year.id}
        for user in (self.student.user, self.parent.user):
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.get('/api/rankings/class/', params).status_code, 403)
        self.client.force_authenticate(user=self.manager)
        self.assertEqual(self.client.get('/api/rankings/class/', params).status_code, 200)
        self.client.force_authenticate(user=self.student.user)
        self.assertEqual(self.client.get('/api/rankings/class/', {**params, 'term': 'second'}).status_code, 200)


class PerTermFeeTests(APITestCase):
    """A fee can be set for one term only; a rate with no term still covers every term."""

    def setUp(self):
        self.year = AcademicYear.objects.create(
            name='2036-2037', start_date=date(2036, 9, 1), end_date=date(2037, 7, 31), is_active=True
        )
        self.klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        self.all_terms = FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='new', amount=50000
        )
        self.manager = User.objects.create_user(username='pt_mgr', password='pw12345!', role='management')
        su = User.objects.create_user(username='pt_stu', password='pw12345!', role='student')
        self.student = Student.objects.create(user=su, student_id='PT1', current_class=self.klass, student_type='new')
        self.client.force_authenticate(user=self.manager)

    def _second(self, amount=60000):
        return FeeStructure.objects.create(
            academic_year=self.year, grade=7, fee_type='tuition', student_type='new', term='second', amount=amount
        )

    def _fee(self, term=None):
        from .views import _resolve_tuition_fee
        fee = _resolve_tuition_fee(self.student, self.year, term=term)
        return fee.amount if fee else None

    def test_without_a_term_rate_every_term_pays_the_same(self):
        self.assertEqual([self._fee(t) for t in ('first', 'second', 'third')], [50000, 50000, 50000])

    def test_a_term_rate_changes_only_that_term(self):
        self._second()
        self.assertEqual([self._fee(t) for t in ('first', 'second', 'third')], [50000, 60000, 50000])

    def test_a_term_rate_beats_a_more_specific_all_terms_rate(self):
        FeeStructure.objects.create(
            academic_year=self.year, grade=7, section='A', fee_type='tuition', student_type='new', amount=55000
        )
        self._second()
        self.assertEqual([self._fee(t) for t in ('first', 'second')], [55000, 60000])

    def test_term_only_rates_work_and_no_term_falls_back_to_the_earliest(self):
        self.all_terms.delete()
        for term, amount in (('third', 70000), ('first', 50000)):
            FeeStructure.objects.create(
                academic_year=self.year, grade=7, fee_type='tuition', student_type='new', term=term, amount=amount
            )
        self.assertEqual([self._fee(t) for t in ('first', 'second', 'third')], [50000, None, 70000])
        self.assertEqual(self._fee(None), 50000)

    def test_a_payment_is_measured_against_its_own_terms_rate(self):
        self._second()
        for term in ('first', 'second'):
            response = self.client.post('/api/fee-payments/', {
                'student': self.student.id, 'academic_year': self.year.id, 'term': term,
                'fee_structure': self.all_terms.id, 'total_amount': 50000, 'transaction_id': f'PT-{term}',
                'amount_paid': 50000, 'payment_method': 'cash', 'due_date': '2036-10-01',
            }, format='json')
            self.assertIn(response.status_code, (200, 201), response.content)
        first = FeePayment.objects.get(term='first')
        second = FeePayment.objects.get(term='second')
        self.assertEqual((first.total_amount, first.status), (50000, 'paid'))
        self.assertEqual((second.total_amount, second.status), (60000, 'partial'))

    def test_editing_a_term_rate_updates_only_that_terms_payments(self):
        rate = self._second()
        for term in ('first', 'second'):
            self.client.post('/api/fee-payments/', {
                'student': self.student.id, 'academic_year': self.year.id, 'term': term,
                'fee_structure': self.all_terms.id, 'total_amount': 50000, 'transaction_id': f'PT-{term}',
                'amount_paid': 50000, 'payment_method': 'cash', 'due_date': '2036-10-01',
            }, format='json')
        self.client.patch(f'/api/fee-structures/{rate.id}/', {'amount': '50000'}, format='json')
        self.assertEqual(
            sorted(FeePayment.objects.values_list('term', 'total_amount', 'status')),
            [('first', 50000, 'paid'), ('second', 50000, 'paid')],
        )

    def test_next_term_box_uses_the_next_terms_rate(self):
        self._second()
        first_card = self.client.get('/api/fees/next-term/', {'term': 'first', 'student': self.student.id}).json()
        second_card = self.client.get('/api/fees/next-term/', {'term': 'second', 'student': self.student.id}).json()
        self.assertEqual(first_card['students'][str(self.student.id)]['fee'], 60000)  # next term = second
        self.assertEqual(second_card['students'][str(self.student.id)]['fee'], 50000)  # next term = third

    def test_student_dashboard_session_total_adds_each_terms_rate(self):
        from .views import _session_tuition_total
        self._second()
        self.assertEqual(_session_tuition_total(self.student, self.year), 160000)

    def test_the_same_class_can_have_a_rate_per_term(self):
        for term, amount in (('first', 1), ('second', 2), ('third', 3)):
            FeeStructure.objects.create(
                academic_year=self.year, grade=7, fee_type='tuition', student_type='new', term=term, amount=amount
            )
        self.assertEqual(FeeStructure.objects.filter(grade=7).count(), 4)


class OptionalSubjectTests(APITestCase):
    """IRK/CRK: only the students chosen for an optional subject have it counted and shown."""

    def setUp(self):
        from .models import Subject, SubjectEnrollment
        self.year = AcademicYear.objects.create(
            name='2037-2038', start_date=date(2037, 9, 1), end_date=date(2038, 7, 31), is_active=True,
            first_term_visible=True,
        )
        self.klass = Class.objects.create(name='SS 1 A', grade=10, section='A', academic_year=self.year)
        self.other_class = Class.objects.create(name='SS 1 B', grade=10, section='B', academic_year=self.year)
        self.maths = Subject.objects.create(name='Mathematics')
        self.irk = Subject.objects.create(name='IRK', is_optional=True)
        self.crk = Subject.objects.create(name='CRK', is_optional=True)
        self.manager = User.objects.create_user(username='os_mgr', password='pw12345!', role='management')
        self.teacher_user = User.objects.create_user(username='os_teacher', password='pw12345!', role='staff')
        Staff.objects.create(user=self.teacher_user, staff_id='OST1')
        self.amina = self._student('Amina')   # takes IRK
        self.chidi = self._student('Chidi')   # takes CRK
        self.bola = self._student('Bola')     # not chosen for either yet
        for st, subj in ((self.amina, self.irk), (self.chidi, self.crk)):
            SubjectEnrollment.objects.create(subject=subj, student=st)
        for st in (self.amina, self.chidi, self.bola):
            for subj, exam in ((self.maths, 50), (self.irk, 0 if st is self.chidi else 50), (self.crk, 0 if st is self.amina else 50)):
                Result.objects.create(
                    student=st, subject=subj, academic_year=self.year, term='first', recorded_class=self.klass,
                    ca1_score=5, ca2_score=5, ca3_score=5, exam_score=exam,
                )

    def _student(self, name):
        user = User.objects.create_user(username=f'os_{name.lower()}', password='pw12345!', first_name=name, role='student')
        return Student.objects.create(user=user, student_id=f'OS-{name}', current_class=self.klass)

    def test_student_sees_only_the_subjects_they_take(self):
        self.client.force_authenticate(user=self.amina.user)
        names = sorted(r['subject_name'] for r in self.client.get('/api/results/').data['results'])
        self.assertEqual(names, ['IRK', 'Mathematics'])
        self.client.force_authenticate(user=self.chidi.user)
        names = sorted(r['subject_name'] for r in self.client.get('/api/results/').data['results'])
        self.assertEqual(names, ['CRK', 'Mathematics'])

    def test_student_not_chosen_for_either_sees_neither(self):
        self.client.force_authenticate(user=self.bola.user)
        names = sorted(r['subject_name'] for r in self.client.get('/api/results/').data['results'])
        self.assertEqual(names, ['Mathematics'])

    def test_management_export_leaves_out_untaken_subjects(self):
        self.client.force_authenticate(user=self.manager)
        rows = self.client.get('/api/results/', {'class_id': self.klass.id}).data['results']
        pairs = sorted((r['student'], r['subject_name']) for r in rows)
        self.assertEqual(len(pairs), 5)  # 3 maths + Amina IRK + Chidi CRK
        self.assertNotIn((self.amina.id, 'CRK'), pairs)
        self.assertNotIn((self.bola.id, 'IRK'), pairs)

    def test_a_zero_in_the_other_subject_does_not_pull_the_average_down(self):
        self.client.force_authenticate(user=self.manager)
        data = self.client.get('/api/rankings/class/', {
            'class_id': self.klass.id, 'term': 'first', 'academic_year': self.year.id,
        }).data
        by_student = {r['student_id']: r for r in data['rankings']}
        self.assertEqual(by_student[self.amina.id]['subject_count'], 2)
        self.assertEqual(by_student[self.amina.id]['average_percentage'], 65.0)  # (65 + 65) / 2, not dragged by the 0 CRK row
        self.assertEqual(by_student[self.bola.id]['subject_count'], 1)

    def test_ticking_a_student_brings_their_results_back(self):
        from .models import SubjectEnrollment
        SubjectEnrollment.objects.create(subject=self.crk, student=self.bola)
        self.client.force_authenticate(user=self.bola.user)
        names = sorted(r['subject_name'] for r in self.client.get('/api/results/').data['results'])
        self.assertEqual(names, ['CRK', 'Mathematics'])

    def test_other_subjects_are_untouched(self):
        self.client.force_authenticate(user=self.bola.user)
        self.assertIn('Mathematics', [r['subject_name'] for r in self.client.get('/api/results/').data['results']])

    def test_management_chooses_students_for_a_class(self):
        self.client.force_authenticate(user=self.manager)
        url = f'/api/subjects/{self.irk.id}/enrollment/'
        got = self.client.get(url, {'class_id': self.klass.id}).data
        self.assertEqual({s['name']: s['enrolled'] for s in got['students']}, {'Amina': True, 'Chidi': False, 'Bola': False})
        saved = self.client.put(url, {'class_id': self.klass.id, 'student_ids': [self.chidi.id, self.bola.id]}, format='json')
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual({s['name']: s['enrolled'] for s in saved.data['students']}, {'Amina': False, 'Chidi': True, 'Bola': True})

    def test_saving_one_class_leaves_other_classes_alone(self):
        from .models import SubjectEnrollment
        user = User.objects.create_user(username='os_other', password='pw12345!', role='student')
        outsider = Student.objects.create(user=user, student_id='OS-Out', current_class=self.other_class)
        SubjectEnrollment.objects.create(subject=self.irk, student=outsider)
        self.client.force_authenticate(user=self.manager)
        self.client.put(f'/api/subjects/{self.irk.id}/enrollment/', {'class_id': self.klass.id, 'student_ids': []}, format='json')
        self.assertTrue(SubjectEnrollment.objects.filter(subject=self.irk, student=outsider).exists())
        self.assertFalse(SubjectEnrollment.objects.filter(subject=self.irk, student=self.amina).exists())

    def test_cannot_choose_students_outside_the_class_or_for_a_normal_subject(self):
        self.client.force_authenticate(user=self.manager)
        user = User.objects.create_user(username='os_out2', password='pw12345!', role='student')
        outsider = Student.objects.create(user=user, student_id='OS-Out2', current_class=self.other_class)
        bad = self.client.put(f'/api/subjects/{self.irk.id}/enrollment/', {'class_id': self.klass.id, 'student_ids': [outsider.id]}, format='json')
        self.assertEqual(bad.status_code, 400)
        normal = self.client.get(f'/api/subjects/{self.maths.id}/enrollment/', {'class_id': self.klass.id})
        self.assertEqual(normal.status_code, 400)

    def test_teachers_can_read_but_only_management_can_save(self):
        self.client.force_authenticate(user=self.teacher_user)
        url = f'/api/subjects/{self.irk.id}/enrollment/'
        self.assertEqual(self.client.get(url, {'class_id': self.klass.id}).status_code, 200)
        self.assertEqual(self.client.put(url, {'class_id': self.klass.id, 'student_ids': []}, format='json').status_code, 403)
        self.client.force_authenticate(user=self.amina.user)
        self.assertEqual(self.client.get(url, {'class_id': self.klass.id}).status_code, 403)

    def test_is_optional_can_be_set_by_management_only(self):
        self.client.force_authenticate(user=self.manager)
        r = self.client.patch(f'/api/subjects/{self.maths.id}/', {'is_optional': True}, format='json')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.data['is_optional'])
        self.client.force_authenticate(user=self.teacher_user)
        self.assertEqual(self.client.patch(f'/api/subjects/{self.maths.id}/', {'is_optional': False}, format='json').status_code, 403)


class RankingsNoPositionTests(APITestCase):
    """The school shows averages, never class positions."""

    def setUp(self):
        from .models import Subject, Parent
        self.year = AcademicYear.objects.create(
            name='2038-2039', start_date=date(2038, 9, 1), end_date=date(2039, 7, 31), is_active=True,
            first_term_visible=True,
        )
        self.klass = Class.objects.create(name='JSS 1 A', grade=7, section='A', academic_year=self.year)
        maths = Subject.objects.create(name='Mathematics')
        self.students = {}
        for name, exam in (('Zainab', 70), ('Ade', 40), ('Musa', 55)):
            user = User.objects.create_user(username=f'np_{name.lower()}', password='pw12345!', first_name=name, role='student')
            st = Student.objects.create(user=user, student_id=f'NP-{name}', current_class=self.klass)
            Result.objects.create(
                student=st, subject=maths, academic_year=self.year, term='first', recorded_class=self.klass,
                ca1_score=5, ca2_score=5, ca3_score=5, exam_score=exam,
            )
            self.students[name] = st
        pu = User.objects.create_user(username='np_parent', password='pw12345!', role='parent')
        self.parent = Parent.objects.create(user=pu, parent_id='NPP1')
        self.parent.children.add(self.students['Ade'])
        self.manager = User.objects.create_user(username='np_mgr', password='pw12345!', role='management')
        self.params = {'class_id': self.klass.id, 'term': 'first', 'academic_year': self.year.id}

    def _get(self, user):
        self.client.force_authenticate(user=user)
        response = self.client.get('/api/rankings/class/', self.params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.data

    def test_no_position_is_returned_and_the_list_is_alphabetical(self):
        data = self._get(self.manager)
        self.assertEqual([r['student_name'] for r in data['rankings']], ['Ade', 'Musa', 'Zainab'])
        self.assertTrue(all('position' not in r for r in data['rankings']))
        self.assertEqual([r['average_percentage'] for r in data['rankings']], [55.0, 70.0, 85.0])

    def test_a_student_gets_only_their_own_average(self):
        rows = self._get(self.students['Musa'].user)['rankings']
        self.assertEqual([r['student_name'] for r in rows], ['Musa'])

    def test_a_parent_gets_only_their_childrens_averages(self):
        rows = self._get(self.parent.user)['rankings']
        self.assertEqual([r['student_name'] for r in rows], ['Ade'])
