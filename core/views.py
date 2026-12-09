from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework_simplejwt.tokens import RefreshToken
from django.contrib.auth import authenticate
from django.db import transaction
from django.db.models import Q, Sum, Count, Prefetch, Exists, OuterRef
from django.utils import timezone
from django.core.files.base import ContentFile
from rest_framework.parsers import MultiPartParser, FormParser
import base64
import io
from django.shortcuts import get_object_or_404
import datetime as _datetime
from .models import (
    User, AcademicYear, Class, Subject, Student, Staff, Parent,
    Result, FeeStructure, FeePayment, PaymentEntry, StaffSalary, Announcement, Attendance, SubjectEnrollment,
    AdmissionSetting, AdmissionFee, Application, ClassLevel, StudentType
)
from .serializers import (
    UserSerializer, LoginSerializer, AcademicYearSerializer,
    ClassSerializer, SubjectSerializer, StudentSerializer,
    StaffSerializer, ParentSerializer, ResultSerializer,
    FeeStructureSerializer, FeePaymentSerializer, StaffSalarySerializer,
    AnnouncementSerializer, AttendanceSerializer,
    AdmissionSettingSerializer, AdmissionFeeSerializer,
    ApplicationSerializer, ApplicationListSerializer,
    ApplicationStartSerializer, ApplicationFormSerializer
)


class IsOwnerOrAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return request.user and request.user.is_authenticated

    def has_object_permission(self, request, view, obj):
        if request.user.role == 'admin' or request.user.role == 'management':
            return True

        # The cashier can look up a student's fee records, never change anything.
        if request.method in permissions.SAFE_METHODS and isinstance(obj, (FeePayment, Student)) and is_cashier(request.user):
            return True

        if request.user.role == 'student' and hasattr(obj, 'user'):
            return obj.user == request.user

        if request.user.role == 'staff':
            if hasattr(obj, 'user') and obj.user == request.user:
                return True
            if hasattr(obj, 'student'):
                try:
                    staff_profile = request.user.staff_profile
                    return (obj.student.current_class and
                           obj.student.current_class.class_teacher == staff_profile)
                except Exception:
                    return False

        if request.user.role == 'parent':
            try:
                parent_profile = request.user.parent_profile
                if hasattr(obj, 'student') and obj.student in parent_profile.children.all():
                    return True
                if hasattr(obj, 'user') and obj.user == request.user:
                    return True
            except Exception:
                return False

        return False


class IsStaffOrAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return request.user.role in ['staff', 'admin', 'management']


class IsManagementOrAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return request.user.role in ['management', 'admin']


def is_cashier(user):
    """A staff member whose designation is Cashier. No separate login role: management just sets the designation."""
    return bool(
        user and user.is_authenticated and user.role == 'staff'
        and Staff.objects.filter(user=user, designation=Staff.Designation.CASHIER).exists()
    )


class IsCashierOrManagement(permissions.BasePermission):
    """Fee desk access: the cashier, management and admin."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        return user.role in ('management', 'admin') or is_cashier(user)


class IsStaffManagementOrAdmin(permissions.BasePermission):
    """Teachers, management and admin. Students and parents may only read."""

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        return request.user.role in ['staff', 'management', 'admin']


class UserViewSet(viewsets.ModelViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def get_permissions(self):
        if self.action == 'create':
            # Only management/admin create accounts (students, staff, parents).
            return [permissions.IsAuthenticated(), IsManagementOrAdmin()]
        return [permissions.IsAuthenticated(), IsOwnerOrAdmin()]

    def get_queryset(self):
        user = self.request.user
        if user.role == 'admin' or user.role == 'management':
            return User.objects.all()
        elif user.role == 'staff':
            try:
                staff_profile = user.staff_profile
                student_ids = []
                try:
                    class_obj = staff_profile.class_teacher
                    student_ids.extend(class_obj.students.values_list('user_id', flat=True))
                except Exception:
                    pass
                return User.objects.filter(Q(id=user.id) | Q(id__in=student_ids))
            except Exception:
                return User.objects.filter(id=user.id)
        elif user.role == 'parent':
            try:
                parent_profile = user.parent_profile
                children_ids = parent_profile.children.values_list('user_id', flat=True)
                return User.objects.filter(Q(id=user.id) | Q(id__in=children_ids))
            except Exception:
                return User.objects.filter(id=user.id)
        else:
            return User.objects.filter(id=user.id)

    @action(detail=False, methods=['get'])
    def profile(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], url_path='change_password')
    def change_password(self, request):
        user = request.user
        current_password = request.data.get('current_password')
        new_password = request.data.get('new_password')

        if not current_password or not new_password:
            return Response({'error': 'Both current and new password are required'}, status=status.HTTP_400_BAD_REQUEST)

        if not user.check_password(current_password):
            return Response({'error': 'Current password is incorrect'}, status=status.HTTP_400_BAD_REQUEST)

        if len(new_password) < 8:
            return Response({'error': 'Password must be at least 8 characters'}, status=status.HTTP_400_BAD_REQUEST)

        user.set_password(new_password)
        user.save()
        return Response({'message': 'Password changed successfully'})

    @action(detail=False, methods=['patch'])
    def update_profile(self, request):
        serializer = self.get_serializer(request.user, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class AcademicYearViewSet(viewsets.ModelViewSet):
    queryset = AcademicYear.objects.all()
    serializer_class = AcademicYearSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsManagementOrAdmin()]

    def perform_update(self, serializer):
        instance = serializer.save()
        # If setting this year as active, deactivate all others
        if instance.is_active:
            AcademicYear.objects.exclude(pk=instance.pk).update(is_active=False)


class ClassViewSet(viewsets.ModelViewSet):
    queryset = Class.objects.all()
    serializer_class = ClassSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsManagementOrAdmin()]


class SubjectViewSet(viewsets.ModelViewSet):
    queryset = Subject.objects.all()
    serializer_class = SubjectSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_permissions(self):
        if self.action in ['list', 'retrieve', 'enrollment']:  # enrollment checks the role itself
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsManagementOrAdmin()]

    def get_queryset(self):
        qs = Subject.objects.all()
        grade = self.request.query_params.get('grade')
        if grade:
            try:
                grade_int = int(grade)
                # Return subjects assigned to this grade OR subjects with no grade restriction
                qs = qs.filter(grades__contains=grade_int) | qs.filter(grades=[])
            except ValueError:
                pass
        return qs

    def _enrollment_payload(self, subject, klass):
        taking = set(SubjectEnrollment.objects.filter(
            subject=subject, student__current_class=klass
        ).values_list('student_id', flat=True))
        students = Student.objects.filter(current_class=klass).select_related('user').order_by('user__first_name', 'user__last_name', 'id')
        return {
            'subject': subject.id,
            'subject_name': subject.name,
            'is_optional': subject.is_optional,
            'class_id': klass.id,
            'students': [
                {
                    'id': st.id,
                    'student_id': st.student_id,
                    'name': st.user.get_full_name(),
                    'enrolled': st.id in taking,
                }
                for st in students
            ],
        }

    @action(detail=True, methods=['get', 'put'], url_path='enrollment')
    def enrollment(self, request, pk=None):
        """
        Who takes an optional subject, for one class. GET lists the class with a flag per
        student (management, admin and staff, so teachers upload only for them).
        PUT {class_id, student_ids} saves the choice for that class (management and admin).
        """
        subject = self.get_object()
        role = request.user.role
        if request.method == 'PUT':
            if role not in ('admin', 'management'):
                return Response({'detail': 'Only management can choose who takes a subject.'}, status=status.HTTP_403_FORBIDDEN)
        elif role not in ('admin', 'management', 'staff'):
            return Response({'detail': 'Not allowed.'}, status=status.HTTP_403_FORBIDDEN)

        data = request.data if request.method == 'PUT' else request.query_params
        klass = Class.objects.filter(pk=data.get('class_id')).first()
        if klass is None:
            return Response({'detail': 'Choose a class.'}, status=status.HTTP_400_BAD_REQUEST)
        if not subject.is_optional:
            return Response({'detail': f'{subject.name} is not an optional subject. Tick "Students choose this subject" first.'},
                            status=status.HTTP_400_BAD_REQUEST)

        if request.method == 'PUT':
            ids = request.data.get('student_ids')
            if not isinstance(ids, list):
                return Response({'detail': 'student_ids must be a list.'}, status=status.HTTP_400_BAD_REQUEST)
            try:
                chosen = {int(i) for i in ids}
            except (TypeError, ValueError):
                return Response({'detail': 'student_ids must be numbers.'}, status=status.HTTP_400_BAD_REQUEST)
            in_class = set(Student.objects.filter(current_class=klass).values_list('id', flat=True))
            if chosen - in_class:
                return Response({'detail': 'Some students are not in this class.'}, status=status.HTTP_400_BAD_REQUEST)
            with transaction.atomic():
                SubjectEnrollment.objects.filter(subject=subject, student_id__in=in_class - chosen).delete()
                existing = set(SubjectEnrollment.objects.filter(subject=subject, student_id__in=chosen).values_list('student_id', flat=True))
                SubjectEnrollment.objects.bulk_create(
                    [SubjectEnrollment(subject=subject, student_id=sid) for sid in chosen - existing]
                )
        return Response(self._enrollment_payload(subject, klass))



class StudentViewSet(viewsets.ModelViewSet):
    queryset = Student.objects.all()
    serializer_class = StudentSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def get_permissions(self):
        if self.action == 'create':
            return [permissions.IsAuthenticated()]
        if self.action in ('destroy', 'delete_impact'):
            # Deleting a student wipes records. Only management/admin may — a
            # student or parent owning the profile must not be able to.
            return [permissions.IsAuthenticated(), IsManagementOrAdmin()]
        return [permissions.IsAuthenticated(), IsOwnerOrAdmin()]

    @staticmethod
    def _delete_counts(student):
        """What deleting this student takes with it (these rows are deleted together with the profile)."""
        return {
            'results': student.results.count(),
            'fee_payments': student.fee_payments.count(),
            'attendance': student.attendance.count(),
        }

    @action(detail=True, methods=['get'], url_path='delete-impact')
    def delete_impact(self, request, pk=None):
        """Shown in the delete box before anything is deleted."""
        student = self.get_object()
        return Response({'student_id': student.student_id, 'counts': self._delete_counts(student)})

    def destroy(self, request, *args, **kwargs):
        student = self.get_object()
        counts = self._delete_counts(student)
        if any(counts.values()) and (request.query_params.get('confirm') or '').strip() != student.student_id:
            parts = [
                f"{counts['results']} result{'s' if counts['results'] != 1 else ''}",
                f"{counts['fee_payments']} fee payment{'s' if counts['fee_payments'] != 1 else ''}",
                f"{counts['attendance']} attendance record{'s' if counts['attendance'] != 1 else ''}",
            ]
            return Response({
                'error': f"{student.student_id} has {', '.join(parts)}. Deleting the student deletes all of them. "
                         f"Type the student ID to confirm.",
                'counts': counts,
                'needs_confirm': True,
            }, status=status.HTTP_409_CONFLICT)
        return super().destroy(request, *args, **kwargs)

    def get_queryset(self):
        return self._scoped_queryset().select_related('user', 'current_class').prefetch_related('parents').order_by('id')

    def _scoped_queryset(self):
        user = self.request.user
        if user.role == 'admin' or user.role == 'management' or is_cashier(user):
            queryset = Student.objects.all()
            class_id = self.request.query_params.get('class_id')
            if class_id:
                queryset = queryset.filter(current_class_id=class_id)
            search = self.request.query_params.get('search')
            if search:
                # Match each whitespace-separated word against first/last name/ID
                # (AND across words) so a full "First Last" query works, not just
                # a single field's substring.
                for term in search.split():
                    queryset = queryset.filter(
                        Q(user__first_name__icontains=term) |
                        Q(user__last_name__icontains=term) |
                        Q(student_id__icontains=term)
                    )
            return queryset
        elif user.role == 'staff':
            try:
                staff_profile = user.staff_profile
                return Student.objects.filter(current_class__class_teacher=staff_profile)
            except Exception:
                return Student.objects.none()
        elif user.role == 'parent':
            try:
                parent_profile = user.parent_profile
                return parent_profile.children.all()
            except Exception:
                return Student.objects.none()
        else:
            try:
                return Student.objects.filter(user=user)
            except Exception:
                return Student.objects.none()


class StaffViewSet(viewsets.ModelViewSet):
    queryset = Staff.objects.all()
    serializer_class = StaffSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def get_permissions(self):
        if self.action == 'create':
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsOwnerOrAdmin()]

    def get_queryset(self):
        return self._scoped_queryset().select_related('user', 'class_teacher__academic_year').prefetch_related('subjects').order_by('id')

    def _scoped_queryset(self):
        user = self.request.user
        if user.role in ['admin', 'management']:
            return Staff.objects.all()
        else:
            try:
                return Staff.objects.filter(user=user)
            except Exception:
                return Staff.objects.none()

    @action(detail=True, methods=['post'], url_path='assign-class')
    def assign_class(self, request, pk=None):
        staff = self.get_object()
        class_id = request.data.get('class_id')

        if not class_id:
            Class.objects.filter(class_teacher=staff).update(class_teacher=None)
            serializer = self.get_serializer(staff)
            return Response(serializer.data)

        try:
            target_class = Class.objects.get(pk=class_id)
        except Class.DoesNotExist:
            return Response({'detail': 'Class not found.'}, status=status.HTTP_404_NOT_FOUND)

        Class.objects.filter(class_teacher=staff).exclude(pk=target_class.pk).update(class_teacher=None)
        target_class.class_teacher = staff
        target_class.save()

        serializer = self.get_serializer(staff)
        return Response(serializer.data)

    @action(detail=True, methods=['post', 'delete'], url_path='signature',
            parser_classes=[MultiPartParser, FormParser])
    def signature(self, request, pk=None):
        """Upload (POST, field 'signature') or remove (DELETE) the staff member's signature."""
        staff = self.get_object()
        if request.user.role not in ['admin', 'management'] and staff.user_id != request.user.id:
            return Response({'detail': 'Not allowed.'}, status=status.HTTP_403_FORBIDDEN)
        if request.method == 'DELETE':
            if staff.signature:
                staff.signature.delete(save=False)
            staff.signature = None
            staff.save(update_fields=['signature'])
            return Response(self.get_serializer(staff).data)
        upload = request.FILES.get('signature')
        if upload is None:
            return Response({'detail': 'Choose an image.'}, status=status.HTTP_400_BAD_REQUEST)
        if upload.size > 5 * 1024 * 1024:
            return Response({'detail': 'Image is too large (max 5 MB).'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            from PIL import Image
            image = Image.open(upload)
            image.load()
            image = image.convert('RGBA')
        except Exception:
            return Response({'detail': 'That file is not a valid image.'}, status=status.HTTP_400_BAD_REQUEST)
        # A photo or scan of a signature on white paper: drop the white so it sits cleanly on the card.
        if image.getchannel('A').getextrema()[0] == 255:
            from PIL import ImageChops
            luminance = image.convert('L')
            alpha = luminance.point(lambda v: max(0, min(255, (240 - v) * 4)))
            image.putalpha(ImageChops.darker(alpha, image.getchannel('A')))
        image.thumbnail((600, 300))
        buffer = io.BytesIO()
        image.save(buffer, format='PNG', optimize=True)
        if staff.signature:
            staff.signature.delete(save=False)
        staff.signature.save(f'signature_{staff.pk}.png', ContentFile(buffer.getvalue()), save=True)
        return Response(self.get_serializer(staff).data)


def _signature_data_url(staff):
    """The signature inlined as a data URL, so the report-card canvas can draw it without cross-origin trouble."""
    if not staff or not staff.signature:
        return None
    try:
        with staff.signature.open('rb') as fh:
            return 'data:image/png;base64,' + base64.b64encode(fh.read()).decode()
    except Exception:
        return None


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def report_signatories(request):
    """Who signs a class's report card: its class teacher and the head (Headmaster below JSS 1, Principal from JSS 1)."""
    klass = get_object_or_404(Class.objects.select_related('class_teacher__user'), pk=request.query_params.get('class_id'))
    is_primary = klass.grade < 7
    designation = Staff.Designation.HEAD_TEACHER if is_primary else Staff.Designation.PRINCIPAL
    heads = list(Staff.objects.filter(designation=designation).select_related('user').order_by('id'))
    head = next((h for h in heads if h.signature), heads[0] if heads else None)
    term = request.query_params.get('term')
    year = AcademicYear.objects.filter(pk=request.query_params.get('academic_year')).first() or klass.academic_year
    report_date = getattr(year, f'{term}_term_report_date', None) if term in ('first', 'second', 'third') else None
    return Response({
        'report_date': report_date.isoformat() if report_date else None,
        'class_teachers': [
            {'name': t.user.get_full_name(), 'signature': _signature_data_url(t)}
            for t in (klass.class_teacher,) if t
        ],
        'head': {
            'title': 'Headmaster' if is_primary else 'Principal',
            'name': head.user.get_full_name() if head else '',
            'signature': _signature_data_url(head),
        },
    })


class ParentViewSet(viewsets.ModelViewSet):
    queryset = Parent.objects.all()
    serializer_class = ParentSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def get_queryset(self):
        user = self.request.user
        qs = Parent.objects.select_related('user').order_by('id').prefetch_related(
            Prefetch('children', queryset=Student.objects.select_related('user', 'current_class'))
        )
        if user.role in ['admin', 'management']:
            return qs
        return qs.filter(user=user)

    def perform_create(self, serializer):
        # Auto-generate parent_id if not provided
        if not serializer.validated_data.get('parent_id'):
            last = Parent.objects.order_by('-id').first()
            next_num = (last.id + 1) if last else 1
            parent_id = f'PAR{next_num:04d}'
            serializer.save(parent_id=parent_id)
        else:
            serializer.save()


def exclude_untaken_optional(qs):
    """
    Leave out results of an optional subject (IRK, CRK...) for students who were
    not chosen to take it, so it never shows on their card or touches their
    average, even if a 0 row was saved for them.
    """
    taken = SubjectEnrollment.objects.filter(subject_id=OuterRef('subject_id'), student_id=OuterRef('student_id'))
    return qs.annotate(_takes_subject=Exists(taken)).exclude(subject__is_optional=True, _takes_subject=False)


def hidden_results_q():
    """
    Results a student or parent must not see yet: the active session's terms that
    management has not made visible (Results Visibility). Earlier sessions are
    left as they are.
    """
    return Q(academic_year__is_active=True) & (
        Q(term='first', academic_year__first_term_visible=False)
        | Q(term='second', academic_year__second_term_visible=False)
        | Q(term='third', academic_year__third_term_visible=False)
        | Q(term='final', academic_year__results_visible=False, academic_year__third_term_visible=False)
    )


def term_is_hidden(academic_year, term):
    """True when this session's term is still hidden from students and parents."""
    if not academic_year or not academic_year.is_active:
        return False
    if term == 'first':
        return not academic_year.first_term_visible
    if term == 'second':
        return not academic_year.second_term_visible
    if term == 'third':
        return not academic_year.third_term_visible
    if term == 'final':
        return not (academic_year.results_visible or academic_year.third_term_visible)
    return False


class ResultViewSet(viewsets.ModelViewSet):
    queryset = Result.objects.all()
    serializer_class = ResultSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def perform_create(self, serializer):
        if self.request.user.role == 'staff':
            serializer.save(uploaded_by=self.request.user.staff_profile)
        else:
            serializer.save()

    def get_queryset(self):
        return exclude_untaken_optional(self._role_queryset())

    def _role_queryset(self):
        user = self.request.user

        if user.role == 'admin' or user.role == 'management':
            return Result.objects.all()
        elif user.role == 'staff':
            try:
                staff_profile = user.staff_profile
                return Result.objects.filter(
                    Q(uploaded_by=staff_profile) |
                    Q(student__current_class__class_teacher=staff_profile)
                )
            except Exception:
                return Result.objects.none()
        elif user.role == 'student':
            try:
                student_profile = user.student_profile
                return Result.objects.filter(student=student_profile).exclude(hidden_results_q())
            except Exception:
                return Result.objects.none()
        elif user.role == 'parent':
            try:
                parent_profile = user.parent_profile
                return Result.objects.filter(student__in=parent_profile.children.all()).exclude(hidden_results_q())
            except Exception:
                return Result.objects.none()
        return Result.objects.none()

    def list(self, request, *args, **kwargs):
        """
        The results list, narrowed on the server when asked (?class_id=&subject=&
        academic_year=&term=) so a screen that needs one class and term no longer
        downloads every result in the school. class_id means the class the result
        was recorded in, or the student's current class when none was recorded,
        the same as the class_id each result reports.
        """
        qs = self.filter_queryset(self.get_queryset()).select_related(
            'student__user', 'student__current_class', 'subject', 'academic_year',
            'recorded_class', 'uploaded_by__user',
        )
        params = request.query_params
        if params.get('class_id'):
            qs = qs.filter(
                Q(recorded_class_id=params['class_id'])
                | Q(recorded_class__isnull=True, student__current_class_id=params['class_id'])
            )
        if params.get('subject'):
            qs = qs.filter(subject_id=params['subject'])
        if params.get('academic_year'):
            qs = qs.filter(academic_year_id=params['academic_year'])
        if params.get('term'):
            qs = qs.filter(term=params['term'])
        qs = qs.order_by('id')

        page = self.paginate_queryset(qs)
        rows = page if page is not None else list(qs)

        # Fee status for the whole batch in one query, not one per result.
        context = self.get_serializer_context()
        context['paid_keys'] = set(
            FeePayment.objects.filter(
                status=FeePayment.PaymentStatus.PAID,
                student_id__in={r.student_id for r in rows},
                academic_year_id__in={r.academic_year_id for r in rows},
            ).values_list('student_id', 'academic_year_id', 'term')
        )
        serializer = self.get_serializer(rows, many=True, context=context)
        if page is not None:
            return self.get_paginated_response(serializer.data)
        return Response(serializer.data)

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.IsAuthenticated(), IsOwnerOrAdmin()]
        elif self.action in ['create', 'update', 'partial_update']:
            return [permissions.IsAuthenticated(), IsStaffOrAdmin()]
        elif self.action == 'export_results':
            return [permissions.IsAuthenticated(), IsStaffOrAdmin()]
        return [permissions.IsAuthenticated(), permissions.IsAdminUser()]

    @action(detail=False, methods=['get'], url_path='export')
    def export_results(self, request):
        user = request.user
        if user.role not in ['staff', 'admin', 'management']:
            return Response({'detail': 'Permission denied.'}, status=status.HTTP_403_FORBIDDEN)

        queryset = self.get_queryset()

        class_id = request.query_params.get('class_id')
        term = request.query_params.get('term')
        academic_year = request.query_params.get('academic_year')

        if class_id:
            queryset = queryset.filter(student__current_class=class_id)
        if term:
            queryset = queryset.filter(term=term)
        if academic_year:
            queryset = queryset.filter(academic_year=academic_year)

        queryset = queryset.order_by(
            'student__user__first_name',
            'student__user__last_name',
            'student__student_id',
            'subject__name',
        )

        import csv
        from django.http import HttpResponse

        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="results_export.csv"'

        writer = csv.writer(response)
        writer.writerow([
            'Student ID', 'Student Name', 'Class', 'Subject', 'Term', 'Academic Year',
            'CA1 Score', 'CA2 Score', 'CA3 Score', 'CA4 Score', 'CA Total',
            'Exam Score', 'Total Marks', 'Percentage', 'Grade', 'Remarks', 'Uploaded By'
        ])

        for result in queryset.select_related('student__user', 'subject', 'academic_year', 'uploaded_by__user'):
            writer.writerow([
                result.student.student_id,
                result.student.user.get_full_name(),
                result.student.current_class.name if result.student.current_class else '',
                result.subject.name,
                result.term,
                result.academic_year.name,
                result.ca1_score,
                result.ca2_score,
                result.ca3_score,
                result.ca4_score,
                result.ca_total,
                result.exam_score,
                result.marks_obtained,
                result.percentage,
                result.grade,
                result.remarks or '',
                result.uploaded_by.user.get_full_name() if result.uploaded_by else ''
            ])

        return response


class FeeStructureViewSet(viewsets.ModelViewSet):
    queryset = FeeStructure.objects.all()
    serializer_class = FeeStructureSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = None

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsManagementOrAdmin()]

    def _refresh_payments(self, fee_structure):
        # A changed fee must reach everyone who already paid under that grade.
        refresh_payment_totals(FeePayment.objects.filter(
            Q(fee_structure__grade=fee_structure.grade) | Q(student__current_class__grade=fee_structure.grade),
            academic_year=fee_structure.academic_year,
        ).distinct())

    def perform_create(self, serializer):
        self._refresh_payments(serializer.save())

    def perform_update(self, serializer):
        self._refresh_payments(serializer.save())

    def destroy(self, request, *args, **kwargs):
        fee_structure = self.get_object()
        paid = FeePayment.objects.filter(fee_structure=fee_structure).count()
        if paid:
            return Response({
                'error': f"Can't delete this fee: {paid} payment{'s are' if paid != 1 else ' is'} recorded under it. "
                         "Edit the amount instead."
            }, status=status.HTTP_400_BAD_REQUEST)
        return super().destroy(request, *args, **kwargs)


TERMS = ('first', 'second', 'third')


def _resolve_tuition_fee(student, academic_year, klass=None, student_type=None, term=None):
    """
    Resolve the most specific tuition rate for a student's current class.
    `klass` and `student_type` let a caller ask "what would this student pay
    in that class" (next session's fee on the report card).

    `term` picks the rate for that term: a rate set for just that term wins
    over a rate with no term (which covers every term). Without a term, the
    all-terms rate is preferred, else the earliest term's rate.
    """
    klass = klass or (student.current_class if student else None)
    if not student or not klass or not academic_year:
        return None

    grade = klass.grade
    section = klass.section
    student_type = student_type or student.student_type

    def find_fee(fee_student_type):
        qs = FeeStructure.objects.filter(
            academic_year=academic_year,
            grade=grade,
            fee_type=FeeStructure.FeeType.TUITION,
            student_type=fee_student_type,
        ).filter(
            # A rate for "All" genders or departments (blank) fits everyone, so
            # e.g. SS 3 Science for all genders matches a male Science student.
            Q(gender=student.gender) | Q(gender='')
        ).filter(
            Q(department=student.department) | Q(department='')
        ).filter(
            Q(section=section) | Q(section='')
        )
        if term:
            # A rate for this term beats the all-terms rate, then the most specific class/student.
            return qs.filter(Q(term=term) | Q(term='')).order_by(
                '-term', '-section', '-gender', '-department'
            ).first()
        return qs.order_by('term', '-section', '-gender', '-department').first()

    fee_structure = find_fee(student_type)
    if not fee_structure and student_type == StudentType.RETURNING:
        fee_structure = find_fee(StudentType.NEW)
    return fee_structure


def _session_tuition_total(student, academic_year, klass=None, student_type=None):
    """What the student pays across the three terms of a session (each term's own rate)."""
    total = 0
    for t in TERMS:
        fee = _resolve_tuition_fee(student, academic_year, klass=klass, student_type=student_type, term=t)
        if fee:
            total += fee.amount
    return total


def no_tuition_fee_message(student, academic_year):
    """
    Say *why* no tuition rate fits a student, so the fix is obvious (the blanket
    "no fee structure" message sent people hunting for a rate that existed).
    """
    cls = student.current_class
    if not cls:
        return "This student is not in a class yet, so there is no fee to charge. Put them in a class first."
    year = academic_year.name if academic_year else 'this session'
    rates = FeeStructure.objects.filter(
        academic_year=academic_year, grade=cls.grade, fee_type=FeeStructure.FeeType.TUITION
    )
    if not rates.exists():
        return (f"No tuition fee is set for {cls.name} (grade {cls.grade}) in {year}. "
                "Add one under Fee Structures before recording a payment.")
    facts = (f"{cls.name}, {student.get_student_type_display().lower()} student, "
             f"gender {student.gender or 'not set'}, department {student.department or 'not set'}")
    listed = '; '.join(
        f"{r.get_student_type_display().lower()} / term {r.term or 'all'} / gender {r.gender or 'all'} / "
        f"department {r.department or 'all'} / section {r.section or 'all'}"
        for r in rates[:6]
    )
    return (f"{rates.count()} tuition fee(s) exist for {cls.name} in {year} but none fit this student "
            f"({facts}). The fees are for: {listed}. Fix the student's details or the fee's "
            "settings so they match.")


def _current_tuition_for_payment(payment):
    """
    The tuition rate a payment should be measured against *today*. For the
    student's current session that is the most specific rate for their class;
    for an older session (the student has since moved up) it is the rate the
    payment was recorded under, which is read live so an edited amount counts.
    """
    student, year, recorded = payment.student, payment.academic_year, payment.fee_structure
    current_class = student.current_class
    if year and current_class and current_class.academic_year_id == year.id:
        resolved = _resolve_tuition_fee(student, year, term=payment.term)
        if resolved:
            return resolved
    if recorded and recorded.fee_type == FeeStructure.FeeType.TUITION:
        return recorded
    return None


def refresh_payment_totals(payments):
    """
    A payment stores the fee and the Paid/Partial status as they were when it
    was recorded, so changing a fee left everyone who had already paid showing
    the old total (paid the new full fee, still "Part paid"). Re-measure each
    payment against the current rate: update its total, and its status from
    what was actually paid. Money received (amount_paid) is never changed.
    Returns how many payments were updated.
    """
    updated = 0
    qs = payments.select_related('student__current_class', 'academic_year', 'fee_structure')
    for payment in qs:
        fee = _current_tuition_for_payment(payment)
        if not fee:
            continue
        total = fee.amount
        paid = payment.amount_paid or 0
        if paid >= total:
            new_status = FeePayment.PaymentStatus.PAID
        elif paid > 0:
            new_status = (
                FeePayment.PaymentStatus.OVERDUE
                if payment.status == FeePayment.PaymentStatus.OVERDUE
                else FeePayment.PaymentStatus.PARTIAL
            )
        elif payment.status == FeePayment.PaymentStatus.PAID:
            new_status = FeePayment.PaymentStatus.PENDING
        else:
            new_status = payment.status
        if (payment.total_amount, payment.status, payment.fee_structure_id) != (total, new_status, fee.id):
            payment.total_amount = total
            payment.status = new_status
            payment.fee_structure = fee
            payment.save(update_fields=['total_amount', 'status', 'fee_structure'])
            updated += 1
    return updated


class FeePaymentViewSet(viewsets.ModelViewSet):
    queryset = FeePayment.objects.all()
    serializer_class = FeePaymentSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]

    def get_permissions(self):
        # Writing a fee payment is a financial record change — restrict it to
        # management/admin so a student or parent can't POST/PATCH their own
        # "paid" status directly (has_object_permission only guards existing
        # objects, not create, so this needs its own check).
        if self.action == 'recalculate':
            return [permissions.IsAuthenticated(), IsCashierOrManagement()]
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [permissions.IsAuthenticated(), IsManagementOrAdmin()]
        return [permissions.IsAuthenticated(), IsOwnerOrAdmin()]

    def get_queryset(self):
        # The serializer reads the student's name, the fee type and the year for
        # every row; without these joins each row cost three extra queries.
        return self._scoped_queryset().select_related('student__user', 'fee_structure', 'academic_year')

    def _scoped_queryset(self):
        user = self.request.user
        if user.role == 'admin' or user.role == 'management' or is_cashier(user):
            queryset = FeePayment.objects.all()
            student_id = self.request.query_params.get('student')
            if student_id:
                queryset = queryset.filter(student_id=student_id)
            return queryset
        elif user.role == 'student':
            try:
                student_profile = user.student_profile
                return FeePayment.objects.filter(student=student_profile)
            except Exception:
                return FeePayment.objects.none()
        elif user.role == 'parent':
            try:
                parent_profile = user.parent_profile
                return FeePayment.objects.filter(student__in=parent_profile.children.all())
            except Exception:
                return FeePayment.objects.none()
        return FeePayment.objects.none()

    @action(detail=False, methods=['post'])
    def recalculate(self, request):
        """Re-measure every payment against today's fee (see refresh_payment_totals)."""
        payments = FeePayment.objects.all()
        year = request.data.get('academic_year')
        if year:
            payments = payments.filter(academic_year_id=year)
        checked = payments.count()
        return Response({'checked': checked, 'updated': refresh_payment_totals(payments)})

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        student = data.get('student')
        academic_year = data.get('academic_year')
        term = data.get('term')
        fee_structure = data.get('fee_structure')
        incoming_amount = data.get('amount_paid') or 0

        resolved_fee_structure = _resolve_tuition_fee(student, academic_year, term=term) or fee_structure
        full_amount = resolved_fee_structure.amount if resolved_fee_structure else None

        if full_amount is None:
            if resolved_fee_structure and hasattr(resolved_fee_structure, 'amount') and resolved_fee_structure.amount is not None:
                full_amount = resolved_fee_structure.amount
            else:
                full_amount = data.get('total_amount') or incoming_amount

        fee_structure = resolved_fee_structure

        existing = FeePayment.objects.filter(
            student=student,
            academic_year=academic_year,
            term=term
        ).first()

        if existing:
            new_amount_paid = (existing.amount_paid or 0) + incoming_amount
            if full_amount:
                new_amount_paid = min(new_amount_paid, full_amount)

            existing.amount_paid = new_amount_paid
            if full_amount:
                existing.total_amount = full_amount

            existing.payment_method = data.get('payment_method') or existing.payment_method
            existing.transaction_id = data.get('transaction_id') or existing.transaction_id
            existing.remarks = data.get('remarks') or existing.remarks
            existing.due_date = data.get('due_date') or existing.due_date

            if full_amount and new_amount_paid >= full_amount:
                existing.status = FeePayment.PaymentStatus.PAID
            elif new_amount_paid > 0:
                existing.status = FeePayment.PaymentStatus.PARTIAL
            else:
                existing.status = FeePayment.PaymentStatus.PENDING

            existing.save()
            output_serializer = self.get_serializer(existing)
            return Response(output_serializer.data, status=status.HTTP_200_OK)

        total_amount = full_amount or incoming_amount
        amount_paid = min(incoming_amount, total_amount)

        if total_amount and amount_paid >= total_amount:
            status_value = FeePayment.PaymentStatus.PAID
        elif amount_paid > 0:
            status_value = FeePayment.PaymentStatus.PARTIAL
        else:
            status_value = FeePayment.PaymentStatus.PENDING

        fee_payment = FeePayment.objects.create(
            student=student,
            fee_structure=fee_structure,
            academic_year=academic_year,
            term=term,
            amount_paid=amount_paid,
            total_amount=total_amount,
            due_date=data.get('due_date'),
            status=status_value,
            payment_method=data.get('payment_method', ''),
            transaction_id=data.get('transaction_id', ''),
            remarks=data.get('remarks', ''),
        )

        output_serializer = self.get_serializer(fee_payment)
        return Response(output_serializer.data, status=status.HTTP_201_CREATED)


class StaffSalaryViewSet(viewsets.ModelViewSet):
    queryset = StaffSalary.objects.select_related('staff__user', 'academic_year').all()
    serializer_class = StaffSalarySerializer
    permission_classes = [IsManagementOrAdmin]

    def get_queryset(self):
        qs = super().get_queryset()
        academic_year = self.request.query_params.get('academic_year')
        month = self.request.query_params.get('month')
        staff_id = self.request.query_params.get('staff')

        if academic_year:
            qs = qs.filter(academic_year_id=academic_year)
        if month:
            qs = qs.filter(month=month)
        if staff_id:
            qs = qs.filter(staff_id=staff_id)
        return qs

    @action(detail=False, methods=['post'], url_path='carry-forward')
    def carry_forward(self, request):
        source_year_id = request.data.get('academic_year')
        source_month = request.data.get('month')
        target_year_id = request.data.get('target_academic_year') or source_year_id

        if not source_year_id or not source_month:
            return Response(
                {'detail': 'academic_year and month are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            source_month = int(source_month)
        except (TypeError, ValueError):
            return Response({'detail': 'month must be a number.'}, status=status.HTTP_400_BAD_REQUEST)

        if source_month not in range(1, 13):
            return Response({'detail': 'month must be between 1 and 12.'}, status=status.HTTP_400_BAD_REQUEST)

        source_salaries = StaffSalary.objects.filter(
            academic_year_id=source_year_id,
            month=source_month,
        )
        if not source_salaries.exists():
            return Response({'detail': 'No salary records found for the selected month.'}, status=status.HTTP_404_NOT_FOUND)

        target_month = source_month % 12 + 1
        created = 0
        skipped = 0

        with transaction.atomic():
            for salary in source_salaries:
                _, was_created = StaffSalary.objects.get_or_create(
                    staff=salary.staff,
                    academic_year_id=target_year_id,
                    month=target_month,
                    defaults={
                        'amount': salary.amount,
                        'paid_date': salary.paid_date,
                        'voucher_number': salary.voucher_number,
                        'account_name': salary.account_name,
                        'account_number': salary.account_number,
                        'bank_name': salary.bank_name,
                    },
                )
                if was_created:
                    created += 1
                else:
                    skipped += 1

        return Response({
            'created': created,
            'skipped': skipped,
            'month': target_month,
            'academic_year': target_year_id,
        }, status=status.HTTP_200_OK)


class AnnouncementViewSet(viewsets.ModelViewSet):
    queryset = Announcement.objects.filter(is_active=True)
    serializer_class = AnnouncementSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        queryset = Announcement.objects.filter(is_active=True)

        if user.role == 'student':
            queryset = queryset.filter(for_students=True)
        elif user.role == 'staff':
            queryset = queryset.filter(for_staff=True)
        elif user.role == 'parent':
            queryset = queryset.filter(for_parents=True)
        elif user.role == 'management':
            queryset = queryset.filter(for_management=True)

        return queryset.order_by('-created_at')

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            return [permissions.IsAuthenticated()]
        return [permissions.IsAuthenticated(), IsManagementOrAdmin()]

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class AttendanceViewSet(viewsets.ModelViewSet):
    queryset = Attendance.objects.all()
    serializer_class = AttendanceSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrAdmin]
    pagination_class = None

    def get_permissions(self):
        # Marking, changing and deleting attendance is for teachers and
        # management; a parent or student can only read their own records.
        if self.action in ['create', 'update', 'partial_update', 'destroy', 'delete_day']:
            return [permissions.IsAuthenticated(), IsStaffManagementOrAdmin()]
        return [permissions.IsAuthenticated(), IsOwnerOrAdmin()]

    @action(detail=False, methods=['get'], url_path='summary')
    def summary(self, request):
        """
        Days present/absent per student for one academic year, counted by the
        database so a report card never needs the whole attendance table.
        Present includes late; absent includes excused, so present + absent = days
        recorded. Scoped like the list: management sees everyone, a teacher their
        class, a student themselves, a parent their children.
        """
        year_id = request.query_params.get('academic_year')
        year = (
            AcademicYear.objects.filter(pk=year_id).first() if year_id
            else AcademicYear.objects.filter(is_active=True).first()
        )
        if not year:
            return Response({'error': 'No academic year found'}, status=status.HTTP_400_BAD_REQUEST)

        qs = self.get_queryset().filter(date__gte=year.start_date, date__lte=year.end_date)
        student_id = request.query_params.get('student')
        class_id = request.query_params.get('class_id')
        if student_id:
            qs = qs.filter(student_id=student_id)
        if class_id:
            qs = qs.filter(student__current_class_id=class_id)

        present_statuses = [Attendance.AttendanceStatus.PRESENT, Attendance.AttendanceStatus.LATE]
        rows = qs.order_by().values('student_id').annotate(
            present=Count('id', filter=Q(status__in=present_statuses)),
            absent=Count('id', filter=~Q(status__in=present_statuses)),
        )
        students = []
        for row in rows:
            total = row['present'] + row['absent']
            students.append({
                'student': row['student_id'],
                'total_days': total,
                'present': row['present'],
                'absent': row['absent'],
                'percentage': round(row['present'] * 100 / total) if total else 0,
            })
        return Response({'academic_year': year.id, 'start_date': year.start_date, 'end_date': year.end_date, 'students': students})

    @action(detail=False, methods=['post'], url_path='delete-day')
    def delete_day(self, request):
        """
        Remove every attendance record for one class on one date, e.g. a
        Saturday or Sunday that was marked by mistake. A teacher can only do
        this for the class they teach; management and admin for any class.
        """
        date = request.data.get('date')
        class_id = request.data.get('class_period')
        if not date or not class_id:
            return Response({'error': 'date and class_period are required'}, status=status.HTTP_400_BAD_REQUEST)
        user = request.user
        if user.role == 'staff':
            teaches = Class.objects.filter(pk=class_id, class_teacher__user=user).exists()
            if not teaches:
                return Response({'error': 'You can only delete attendance for your own class'},
                                status=status.HTTP_403_FORBIDDEN)
        try:
            deleted, _ = Attendance.objects.filter(date=date, class_period_id=class_id).delete()
        except (ValueError, TypeError):
            return Response({'error': 'Invalid date or class'}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'deleted': deleted})

    def get_queryset(self):
        date = self.request.query_params.get('date')
        user = self.request.user

        if user.role == 'admin' or user.role == 'management':
            qs = Attendance.objects.all()
        elif user.role == 'staff':
            try:
                staff_profile = user.staff_profile
                qs = Attendance.objects.filter(class_period__class_teacher=staff_profile)
            except Exception:
                qs = Attendance.objects.none()
        elif user.role == 'student':
            try:
                student_profile = user.student_profile
                qs = Attendance.objects.filter(student=student_profile)
            except Exception:
                qs = Attendance.objects.none()
        elif user.role == 'parent':
            try:
                parent_profile = user.parent_profile
                qs = Attendance.objects.filter(student__in=parent_profile.children.all())
            except Exception:
                qs = Attendance.objects.none()
        else:
            qs = Attendance.objects.none()

        if date:
            qs = qs.filter(date=date)

        return qs


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def toggle_results_visibility(request):
    if request.user.role not in ['management', 'admin']:
        return Response({'error': 'Permission denied'}, status=status.HTTP_403_FORBIDDEN)

    academic_year_id = request.data.get('academic_year_id')
    visible = request.data.get('visible')
    term = request.data.get('term')  # optional: 'first', 'second', 'third'

    if academic_year_id is None or visible is None:
        return Response({'error': 'academic_year_id and visible are required'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        academic_year = AcademicYear.objects.get(id=academic_year_id)
    except AcademicYear.DoesNotExist:
        return Response({'error': 'Academic year not found'}, status=status.HTTP_404_NOT_FOUND)

    if term == 'first':
        academic_year.first_term_visible = bool(visible)
    elif term == 'second':
        academic_year.second_term_visible = bool(visible)
    elif term == 'third':
        academic_year.third_term_visible = bool(visible)
    else:
        # Toggle all terms together
        academic_year.results_visible = bool(visible)
        academic_year.first_term_visible = bool(visible)
        academic_year.second_term_visible = bool(visible)
        academic_year.third_term_visible = bool(visible)

    academic_year.save()

    return Response({
        'id': academic_year.id,
        'name': academic_year.name,
        'results_visible': academic_year.results_visible,
        'first_term_visible': academic_year.first_term_visible,
        'second_term_visible': academic_year.second_term_visible,
        'third_term_visible': academic_year.third_term_visible,
    })


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def flutterwave_webhook(request):
    """
    Flutterwave calls this endpoint directly when a payment completes.
    Runs server-to-server — independent of the user's browser.
    """
    from django.conf import settings as django_settings
    import calendar
    from datetime import date

    # Verify the webhook signature
    webhook_hash = getattr(django_settings, 'FLUTTERWAVE_WEBHOOK_HASH', '')
    if webhook_hash:
        received_hash = request.headers.get('verif-hash', '')
        if received_hash != webhook_hash:
            return Response({'error': 'Invalid webhook signature'}, status=status.HTTP_401_UNAUTHORIZED)

    data = request.data
    event = data.get('event', '')

    # Only handle successful charge events
    if event != 'charge.completed':
        return Response({'status': 'ignored'})

    tx_data = data.get('data', {})

    if tx_data.get('status') not in ['successful', 'completed']:
        return Response({'status': 'ignored'})

    if tx_data.get('currency') != 'NGN':
        return Response({'status': 'ignored'})

    transaction_id = tx_data.get('id')
    tx_ref = tx_data.get('tx_ref', '')
    verified_amount = float(tx_data.get('amount', 0))

    if not transaction_id:
        return Response({'error': 'No transaction ID'}, status=status.HTTP_400_BAD_REQUEST)

    # Admission fees arrive here too. Flutterwave allows only one webhook URL
    # per account, and this is the one already registered — so route anything
    # whose tx_ref is an application reference to the admissions handler
    # instead of letting it fall through the school-fee logic below.
    application = Application.objects.filter(reference=tx_ref).first()
    if application:
        if application.paid_at:
            return Response({'status': 'already_recorded'})

        verified = _verify_with_flutterwave(transaction_id)
        if not verified:
            return Response({'status': 'verification_failed'})

        _mark_application_paid(
            application, transaction_id, float(verified.get('amount', 0)), tx_ref
        )
        return Response({'status': 'recorded'})

    # Idempotency — already recorded
    if FeePayment.objects.filter(transaction_id=str(transaction_id)).exists():
        return Response({'status': 'already_recorded'})

    verified = _verify_with_flutterwave(transaction_id)
    if not verified:
        return Response({'status': 'verification_failed'})
    verified_amount = float(verified.get('amount', 0))

    # The fees page sends student_id/term/academic_year as Flutterwave meta.
    # Prefer the copy from the verify call (Flutterwave's own record); the
    # webhook body may carry it as `meta` or `meta_data`.
    meta = verified.get('meta') or tx_data.get('meta') or tx_data.get('meta_data') or {}
    if not isinstance(meta, dict):
        meta = {}
    student_id = meta.get('student_id')

    # Older payments carry no meta: tx_ref is school_fee_{user_id}_{timestamp},
    # which identifies a paying student (not a parent's child).
    if not student_id and tx_ref.startswith('school_fee_'):
        try:
            user_id = int(tx_ref.split('_')[2])
            student = Student.objects.filter(user_id=user_id).first()
            if student:
                student_id = student.id
        except (IndexError, ValueError):
            pass

    if not student_id:
        return Response({'error': 'Could not identify student'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        student = Student.objects.get(id=student_id)
    except (Student.DoesNotExist, ValueError, TypeError):
        return Response({'error': 'Student not found'}, status=status.HTTP_404_NOT_FOUND)

    academic_year = None
    if meta.get('academic_year'):
        academic_year = AcademicYear.objects.filter(id=meta.get('academic_year')).first()
    academic_year = academic_year or AcademicYear.objects.filter(is_active=True).first()
    if not academic_year:
        return Response({'error': 'No active academic year'}, status=status.HTTP_400_BAD_REQUEST)

    # Term from meta, else the first term not yet fully paid
    term = meta.get('term')
    if term not in ('first', 'second', 'third'):
        term = None
        for t in ['first', 'second', 'third']:
            if not FeePayment.objects.filter(student=student, academic_year=academic_year, term=t, status='paid').exists():
                term = t
                break
    if not term:
        term = 'first'

    fee_structure = _resolve_tuition_fee(student, academic_year, term=term)
    if not fee_structure:
        return Response({'error': no_tuition_fee_message(student, academic_year)}, status=status.HTTP_400_BAD_REQUEST)
    total_amount = float(fee_structure.amount)

    today = date.today()
    last_day = calendar.monthrange(today.year, today.month)[1]
    due_date = date(today.year, today.month, last_day)

    existing = FeePayment.objects.filter(student=student, academic_year=academic_year, term=term).first()
    if existing:
        new_paid = min(float(existing.amount_paid or 0) + verified_amount, total_amount)
        existing.amount_paid = new_paid
        existing.total_amount = total_amount
        existing.status = FeePayment.PaymentStatus.PAID if new_paid >= total_amount else FeePayment.PaymentStatus.PARTIAL
        existing.transaction_id = str(transaction_id)
        existing.payment_method = 'flutterwave'
        existing.save()
    else:
        payment_status = FeePayment.PaymentStatus.PAID if verified_amount >= total_amount else FeePayment.PaymentStatus.PARTIAL
        FeePayment.objects.create(
            student=student,
            fee_structure=fee_structure,
            academic_year=academic_year,
            term=term,
            amount_paid=verified_amount,
            total_amount=total_amount,
            status=payment_status,
            payment_method='flutterwave',
            transaction_id=str(transaction_id),
            due_date=due_date,
        )

    return Response({'status': 'recorded'})


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def verify_flutterwave_payment(request):
    import requests as http_requests
    from django.conf import settings as django_settings
    import calendar
    from datetime import date

    transaction_id = request.data.get('transaction_id')
    student_id = request.data.get('student_id')
    term = request.data.get('term')
    academic_year_id = request.data.get('academic_year')
    expected_amount = request.data.get('expected_amount')
    remarks = request.data.get('remarks', '')

    if not transaction_id:
        return Response({'error': 'transaction_id is required'}, status=status.HTTP_400_BAD_REQUEST)

    # Idempotency — already recorded for this transaction
    existing_payment = FeePayment.objects.filter(transaction_id=str(transaction_id)).first()
    if existing_payment:
        from .serializers import FeePaymentSerializer
        return Response(FeePaymentSerializer(existing_payment).data, status=status.HTTP_200_OK)

    # Verify with Flutterwave
    secret_key = getattr(django_settings, 'FLUTTERWAVE_SECRET_KEY', '')
    if not secret_key:
        return Response({'error': 'Payment verification not configured on server'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    try:
        flw_response = http_requests.get(
            f'https://api.flutterwave.com/v3/transactions/{transaction_id}/verify',
            headers={'Authorization': f'Bearer {secret_key}'},
            timeout=30,
        )
    except Exception as e:
        return Response({'error': f'Verification request failed: {str(e)}'}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    if flw_response.status_code != 200:
        return Response({'error': 'Flutterwave verification failed'}, status=status.HTTP_400_BAD_REQUEST)

    flw_data = flw_response.json()

    if flw_data.get('status') != 'success':
        return Response({'error': 'Transaction could not be verified'}, status=status.HTTP_400_BAD_REQUEST)

    tx_data = flw_data.get('data', {})

    if tx_data.get('status') not in ['successful', 'completed']:
        return Response({'error': f'Transaction status: {tx_data.get("status")}'}, status=status.HTTP_400_BAD_REQUEST)

    if tx_data.get('currency') != 'NGN':
        return Response({'error': 'Invalid currency'}, status=status.HTTP_400_BAD_REQUEST)

    verified_amount = float(tx_data.get('amount', 0))

    if expected_amount and abs(verified_amount - float(expected_amount)) > 1:
        return Response({
            'error': f'Amount mismatch: expected ₦{expected_amount}, verified ₦{verified_amount}'
        }, status=status.HTTP_400_BAD_REQUEST)

    # Get student
    try:
        student = Student.objects.get(id=student_id)
    except Student.DoesNotExist:
        return Response({'error': 'Student not found'}, status=status.HTTP_404_NOT_FOUND)

    # Get academic year
    try:
        academic_year_obj = AcademicYear.objects.get(id=academic_year_id)
    except AcademicYear.DoesNotExist:
        return Response({'error': 'Academic year not found'}, status=status.HTTP_404_NOT_FOUND)

    # Resolve the same specific rate shown to the student before recording payment.
    fee_structure = _resolve_tuition_fee(student, academic_year_obj, term=term if term in TERMS else None)

    total_amount = float(fee_structure.amount) if fee_structure else verified_amount

    # Due date = end of current month
    today = date.today()
    last_day = calendar.monthrange(today.year, today.month)[1]
    due_date = date(today.year, today.month, last_day)

    # Partial payment — add to existing record
    existing = FeePayment.objects.filter(
        student=student,
        academic_year=academic_year_obj,
        term=term,
    ).first()

    if existing:
        new_amount_paid = float(existing.amount_paid or 0) + verified_amount
        new_amount_paid = min(new_amount_paid, total_amount)
        existing.amount_paid = new_amount_paid
        existing.total_amount = total_amount
        existing.status = FeePayment.PaymentStatus.PAID if new_amount_paid >= total_amount else FeePayment.PaymentStatus.PARTIAL
        existing.transaction_id = str(transaction_id)
        existing.payment_method = 'flutterwave'
        existing.remarks = remarks or existing.remarks
        existing.save()
        from .serializers import FeePaymentSerializer
        return Response(FeePaymentSerializer(existing).data, status=status.HTTP_200_OK)

    # New payment
    payment_status = FeePayment.PaymentStatus.PAID if verified_amount >= total_amount else FeePayment.PaymentStatus.PARTIAL

    payment = FeePayment.objects.create(
        student=student,
        fee_structure=fee_structure,
        academic_year=academic_year_obj,
        term=term,
        amount_paid=verified_amount,
        total_amount=total_amount,
        status=payment_status,
        payment_method='flutterwave',
        transaction_id=str(transaction_id),
        remarks=remarks,
        due_date=due_date,
    )

    from .serializers import FeePaymentSerializer
    return Response(FeePaymentSerializer(payment).data, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([IsCashierOrManagement])
def record_manual_payment(request):
    """
    Cashier, management or admin recording an offline payment (cash, bank transfer, POS, etc.).
    Reuses the same resolve/accumulate/status logic as the Flutterwave path so the
    resulting FeePayment is indistinguishable to the student/parent portals — only
    payment_method differs from 'flutterwave'.
    """
    import uuid
    import calendar
    from datetime import date

    student_id = request.data.get('student_id')
    academic_year_id = request.data.get('academic_year')
    term = request.data.get('term')
    amount = request.data.get('amount')
    payment_method = (request.data.get('payment_method') or '').strip()
    reference = (request.data.get('reference') or '').strip()
    remarks = request.data.get('remarks', '')

    if not student_id:
        return Response({'error': 'student_id is required'}, status=status.HTTP_400_BAD_REQUEST)
    if not payment_method:
        return Response({'error': 'payment_method is required'}, status=status.HTTP_400_BAD_REQUEST)
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return Response({'error': 'A valid amount is required'}, status=status.HTTP_400_BAD_REQUEST)
    if amount <= 0:
        return Response({'error': 'Amount must be greater than zero'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        student = Student.objects.get(id=student_id)
    except Student.DoesNotExist:
        return Response({'error': 'Student not found'}, status=status.HTTP_404_NOT_FOUND)

    if academic_year_id:
        try:
            academic_year = AcademicYear.objects.get(id=academic_year_id)
        except AcademicYear.DoesNotExist:
            return Response({'error': 'Academic year not found'}, status=status.HTTP_404_NOT_FOUND)
    else:
        academic_year = AcademicYear.objects.filter(is_active=True).first()
        if not academic_year:
            return Response({'error': 'No active academic year'}, status=status.HTTP_400_BAD_REQUEST)

    if not term:
        for t in ['first', 'second', 'third']:
            if not FeePayment.objects.filter(student=student, academic_year=academic_year, term=t, status='paid').exists():
                term = t
                break
        term = term or 'first'

    fee_structure = _resolve_tuition_fee(student, academic_year, term=term)
    if not fee_structure:
        return Response({
            'error': no_tuition_fee_message(student, academic_year)
        }, status=status.HTTP_400_BAD_REQUEST)
    total_amount = float(fee_structure.amount)

    today = date.today()
    last_day = calendar.monthrange(today.year, today.month)[1]
    due_date = date(today.year, today.month, last_day)

    transaction_id = reference or f"MANUAL-{uuid.uuid4().hex[:10].upper()}"

    from .serializers import FeePaymentSerializer

    existing = FeePayment.objects.filter(student=student, academic_year=academic_year, term=term).first()
    if existing and existing.status == FeePayment.PaymentStatus.PAID:
        return Response({
            'error': f"{term.capitalize()} Term is already fully paid "
                     f"(₦{existing.amount_paid:,.2f} of ₦{existing.total_amount:,.2f}). "
                     f"Choose a different term."
        }, status=status.HTTP_400_BAD_REQUEST)

    # Money taken must match what is owed: refuse (rather than silently trim) an
    # amount above the balance, so the cashier's till and the records agree.
    balance = total_amount - float(existing.amount_paid or 0 if existing else 0)
    if amount > balance + 0.005:
        return Response({
            'error': f"{term.capitalize()} Term's balance is ₦{max(balance, 0):,.2f} but ₦{amount:,.2f} was entered. "
                     "Enter the balance or less."
        }, status=status.HTTP_400_BAD_REQUEST)

    if existing:
        new_amount_paid = min(float(existing.amount_paid or 0) + amount, total_amount)
        existing.amount_paid = new_amount_paid
        existing.total_amount = total_amount
        existing.status = FeePayment.PaymentStatus.PAID if new_amount_paid >= total_amount else FeePayment.PaymentStatus.PARTIAL
        existing.transaction_id = transaction_id
        existing.payment_method = payment_method
        existing.remarks = remarks or existing.remarks
        existing._recorded_by = request.user
        existing.save()
        return Response(FeePaymentSerializer(existing).data, status=status.HTTP_200_OK)

    payment_status = FeePayment.PaymentStatus.PAID if amount >= total_amount else FeePayment.PaymentStatus.PARTIAL
    payment = FeePayment(
        student=student,
        fee_structure=fee_structure,
        academic_year=academic_year,
        term=term,
        amount_paid=amount,
        total_amount=total_amount,
        status=payment_status,
        payment_method=payment_method,
        transaction_id=transaction_id,
        remarks=remarks,
        due_date=due_date,
    )
    payment._recorded_by = request.user
    payment.save()
    return Response(FeePaymentSerializer(payment).data, status=status.HTTP_201_CREATED)


# Nigeria is UTC+1 all year (no daylight saving), and the server runs on UTC,
# so "today" for the cashier is worked out here rather than from server time.
SCHOOL_TZ = _datetime.timezone(_datetime.timedelta(hours=1))


def school_today():
    return timezone.now().astimezone(SCHOOL_TZ).date()


def _day_bounds(day):
    """[start, end) of a calendar day in school time, as aware datetimes (no DB timezone tables needed)."""
    from datetime import datetime, time, timedelta
    start = datetime.combine(day, time.min, tzinfo=SCHOOL_TZ)
    return start, start + timedelta(days=1)


def _entry_serializer_context(entries):
    """paid_to_date for each entry in one pass, so a day's list costs two queries, not one per row."""
    payment_ids = {e.payment_id for e in entries}
    running = {}
    lookup = {}
    for entry in PaymentEntry.objects.filter(payment_id__in=payment_ids).order_by('created_at', 'id'):
        running[entry.payment_id] = running.get(entry.payment_id, 0) + entry.amount
        lookup[entry.pk] = running[entry.payment_id]
    return {'paid_to_date': lookup}


@api_view(['GET'])
@permission_classes([IsCashierOrManagement])
def cashier_summary(request):
    """
    The cashier's home screen: money taken on one day (default today), this
    week, this month and this session, plus that day's payments for the till
    count. Built from PaymentEntry so a part-payment counts on the day it came
    in, not the day the term's record was first created.
    """
    from datetime import date, timedelta
    from django.db.models import Count
    from .serializers import PaymentEntrySerializer

    raw_date = request.query_params.get('date')
    try:
        day = date.fromisoformat(raw_date) if raw_date else school_today()
    except ValueError:
        return Response({'error': 'date must look like 2026-12-01'}, status=status.HTTP_400_BAD_REQUEST)

    def total(qs):
        return float(qs.aggregate(t=Sum('amount'))['t'] or 0)

    day_start, day_end = _day_bounds(day)
    day_qs = PaymentEntry.objects.filter(created_at__gte=day_start, created_at__lt=day_end)
    week_start = _day_bounds(day - timedelta(days=day.weekday()))[0]
    month_start = _day_bounds(day.replace(day=1))[0]

    by_method = {}
    for row in day_qs.values('method').annotate(total=Sum('amount'), count=Count('id')):
        label = (row['method'] or '').strip() or 'Other'
        # "cash" and "Cash" are the same till; keep the first spelling seen ("POS" stays "POS").
        entry = by_method.setdefault(label.casefold(), {'method': label, 'total': 0.0, 'count': 0})
        entry['total'] += float(row['total'] or 0)
        entry['count'] += row['count']

    active_year = AcademicYear.objects.filter(is_active=True).first()
    session = None
    if active_year:
        year_qs = PaymentEntry.objects.filter(payment__academic_year=active_year)
        session = {
            'name': active_year.name,
            'total': total(year_qs),
            'by_term': {t: total(year_qs.filter(payment__term=t)) for t in ('first', 'second', 'third')},
        }

    entries = list(
        day_qs.select_related(
            'payment__student__user', 'payment__student__current_class', 'payment__academic_year', 'recorded_by'
        )
    )
    context = _entry_serializer_context(entries)
    return Response({
        'date': day.isoformat(),
        'day': {
            'total': total(day_qs),
            'count': len(entries),
            'by_method': sorted(by_method.values(), key=lambda m: -m['total']),
        },
        'week_total': total(PaymentEntry.objects.filter(created_at__gte=week_start, created_at__lt=day_end)),
        'month_total': total(PaymentEntry.objects.filter(created_at__gte=month_start, created_at__lt=day_end)),
        'session': session,
        'entries': PaymentEntrySerializer(entries, many=True, context=context).data,
    })


@api_view(['GET'])
@permission_classes([IsCashierOrManagement])
def payment_receipt(request, entry_id):
    """One receipt: the single payment event, with the balance left on that term afterwards."""
    from .serializers import PaymentEntrySerializer
    entry = get_object_or_404(
        PaymentEntry.objects.select_related(
            'payment__student__user', 'payment__student__current_class', 'payment__academic_year', 'recorded_by'
        ),
        pk=entry_id,
    )
    return Response(PaymentEntrySerializer(entry).data)


TERM_LABELS = {'first': 'First Term', 'second': 'Second Term', 'third': 'Third Term'}
HIGHEST_GRADE = 12  # SS 3: the last class, so its students graduate after the third term


def _can_see_student_fees(user, student):
    if user.role in ('admin', 'management') or is_cashier(user):
        return True
    if user.role == 'student':
        return student.user_id == user.id
    if user.role == 'parent':
        return user.parent_profile.children.filter(pk=student.pk).exists() if hasattr(user, 'parent_profile') else False
    if user.role == 'staff':
        cls = student.current_class
        return bool(cls and cls.class_teacher_id and cls.class_teacher.user_id == user.id)
    return False


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def next_term_info(request):
    """
    The "Next term" box on a report card: the fee the student will pay next
    term (same rules as every other fee lookup) and when the term begins.
    After the third term it looks at the next session and the
    next class up. Fee is null when it cannot be worked out yet (no fee set
    up, no next session), and the card says "to be announced".

    Params: term (first|second|third), academic_year (default active), and
    either student (one student) or class_id (a whole class, for the export).
    """
    term = request.query_params.get('term')
    if term not in TERM_LABELS:
        return Response({'error': 'term must be first, second or third'}, status=status.HTTP_400_BAD_REQUEST)
    year_id = request.query_params.get('academic_year')
    year = AcademicYear.objects.filter(pk=year_id).first() if year_id else AcademicYear.objects.filter(is_active=True).first()
    if not year:
        return Response({'error': 'No academic year found'}, status=status.HTTP_400_BAD_REQUEST)

    student_id = request.query_params.get('student')
    class_id = request.query_params.get('class_id')
    if student_id:
        students = list(Student.objects.filter(pk=student_id).select_related('current_class__class_teacher__user'))
        if not students:
            return Response({'error': 'Student not found'}, status=status.HTTP_404_NOT_FOUND)
    elif class_id:
        students = list(Student.objects.filter(current_class_id=class_id).select_related('current_class'))
    else:
        return Response({'error': 'student or class_id is required'}, status=status.HTTP_400_BAD_REQUEST)
    if any(not _can_see_student_fees(request.user, s) for s in students):
        return Response({'error': 'Not allowed'}, status=status.HTTP_403_FORBIDDEN)

    next_year = None
    if term == 'third':
        next_year = AcademicYear.objects.filter(start_date__gt=year.start_date).order_by('start_date').first()
        next_term = 'first'
        resumption = next_year.first_term_resumes if next_year else None
    else:
        next_term = 'second' if term == 'first' else 'third'
        resumption = year.second_term_resumes if term == 'first' else year.third_term_resumes

    results = {}
    for student in students:
        cls = student.current_class
        info = {'fee': None, 'class_name': cls.name if cls else '', 'graduating': False}
        if cls and term != 'third' and cls.academic_year_id == year.id:
            fee = _resolve_tuition_fee(student, year, term=next_term)
            info['fee'] = float(fee.amount) if fee else None
        elif cls and term == 'third' and cls.academic_year_id == year.id:
            if cls.grade >= HIGHEST_GRADE:
                info['graduating'] = True
            elif next_year:
                grade = cls.grade + 1 if cls.grade + 1 != 0 else 1  # Nursery 2 (-1) goes to Primary 1 (1)
                candidates = Class.objects.filter(academic_year=next_year, grade=grade)
                next_class = candidates.filter(section=cls.section).first() or candidates.first()
                if next_class:
                    info['class_name'] = next_class.name
                    fee = _resolve_tuition_fee(student, next_year, klass=next_class, student_type=StudentType.RETURNING, term='first')
                    info['fee'] = float(fee.amount) if fee else None
        results[str(student.pk)] = info

    return Response({
        'term': term,
        'next_term': next_term,
        'next_term_label': TERM_LABELS[next_term],
        'next_session': next_year.name if next_year else None,
        'resumption_date': resumption,
        'students': results,
    })


def _check_exam_portal_key(request):
    """Shared-secret check for the exam portal integration — same pattern as
    the Flutterwave webhooks (AllowAny + compare a header against a settings
    value), since there's no service-account/API-key auth mechanism in this
    codebase otherwise."""
    import hmac
    from django.conf import settings as django_settings
    expected = getattr(django_settings, 'EXAM_PORTAL_API_KEY', '')
    # Constant-time compare, so the key can't be guessed byte by byte from response timing.
    return bool(expected) and hmac.compare_digest(request.headers.get('X-Exam-Portal-Key', ''), expected)


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def exam_portal_roster(request):
    """
    Bundled read for the exam portal's roster sync: academic years, classes,
    subjects, students, staff, and management/admin accounts in one payload.
    Not paginated — this is a trusted internal integration pulling
    school-scale data, not a public API.
    """
    if not _check_exam_portal_key(request):
        return Response({'error': 'Invalid or missing API key'}, status=status.HTTP_401_UNAUTHORIZED)

    academic_year_id = request.query_params.get('academic_year')

    years = AcademicYear.objects.all()
    if academic_year_id:
        years = years.filter(id=academic_year_id)

    classes = Class.objects.all()
    subjects = Subject.objects.all()
    students = Student.objects.select_related('user', 'current_class')
    staff = Staff.objects.select_related('user')
    # Active accounts only: anyone deactivated here drops off the list, and the
    # exam portal then disables their management access on its next sync.
    managers = User.objects.filter(
        role__in=[User.Role.ADMIN, User.Role.MANAGEMENT], is_active=True
    ).order_by('id')
    if academic_year_id:
        classes = classes.filter(academic_year_id=academic_year_id)
        students = students.filter(current_class__academic_year_id=academic_year_id)

    def full_name(user):
        name = user.get_full_name().strip()
        return name if name else user.username

    return Response({
        'academic_years': [
            {
                'id': y.id,
                'name': y.name,
                'start_date': y.start_date,
                'end_date': y.end_date,
                'is_active': y.is_active,
            }
            for y in years
        ],
        'classes': [
            {
                'id': c.id,
                'name': c.name,
                'grade': c.grade,
                'section': c.section,
                'academic_year_id': c.academic_year_id,
            }
            for c in classes
        ],
        'subjects': [
            # grades: the class grades that take this subject; empty means every class.
            {'id': s.id, 'name': s.name, 'code': s.code, 'grades': s.grades}
            for s in subjects
        ],
        'students': [
            {
                'id': s.id,
                'student_id': s.student_id,
                'full_name': full_name(s.user),
                'current_class_id': s.current_class_id,
                'is_active': s.user.is_active,
            }
            for s in students
        ],
        'staff': [
            {
                'id': st.id,
                'staff_id': st.staff_id,
                'full_name': full_name(st.user),
                'designation': st.designation,
                'is_active': st.user.is_active,
            }
            for st in staff
        ],
        'managers': [
            {
                'id': u.id,
                'username': u.username,
                'full_name': full_name(u),
                'role': u.role,
                'is_active': u.is_active,
            }
            for u in managers
        ],
    })


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def record_exam_result(request):
    """
    Exam portal pushing a graded test's score into raddai. Writes only the
    one Result slot the caller names (score_field) — never the other three —
    so a teacher's already-entered CA/exam scores on the same row survive
    untouched. Always goes through .save(), never a raw .update(), so
    Result.save()'s marks_obtained/grade recompute correctly.
    """
    from decimal import Decimal, InvalidOperation

    if not _check_exam_portal_key(request):
        return Response({'error': 'Invalid or missing API key'}, status=status.HTTP_401_UNAUTHORIZED)

    student_id = request.data.get('student_id')
    subject_id = request.data.get('subject_id')
    academic_year_id = request.data.get('academic_year_id')
    term = request.data.get('term')
    score_field = request.data.get('score_field')
    score = request.data.get('score')

    if not all([student_id, subject_id, academic_year_id, term, score_field]) or score is None:
        return Response(
            {'error': 'student_id, subject_id, academic_year_id, term, score_field, and score are all required'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    allowed_fields = {'ca1_score': 10, 'ca2_score': 10, 'ca3_score': 10, 'exam_score': 70}
    if score_field not in allowed_fields:
        return Response({'error': f'score_field must be one of {list(allowed_fields)}'}, status=status.HTTP_400_BAD_REQUEST)

    if term not in Result.Term.values:
        return Response({'error': f'term must be one of {list(Result.Term.values)}'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        score = Decimal(str(score))
    except InvalidOperation:
        return Response({'error': 'score must be a valid number'}, status=status.HTTP_400_BAD_REQUEST)

    max_score = allowed_fields[score_field]
    if score < 0 or score > max_score:
        return Response({'error': f'score for {score_field} must be between 0 and {max_score}'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        student = Student.objects.get(id=student_id)
    except Student.DoesNotExist:
        return Response({'error': 'Student not found'}, status=status.HTTP_404_NOT_FOUND)

    try:
        subject = Subject.objects.get(id=subject_id)
    except Subject.DoesNotExist:
        return Response({'error': 'Subject not found'}, status=status.HTTP_404_NOT_FOUND)

    try:
        academic_year = AcademicYear.objects.get(id=academic_year_id)
    except AcademicYear.DoesNotExist:
        return Response({'error': 'Academic year not found'}, status=status.HTTP_404_NOT_FOUND)

    result, created = Result.objects.get_or_create(
        student=student, subject=subject, academic_year=academic_year, term=term,
        defaults={score_field: score, 'recorded_class': student.current_class},
    )
    if not created:
        setattr(result, score_field, score)
        result.save()

    return Response(ResultSerializer(result).data, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def login_view(request):
    serializer = LoginSerializer(data=request.data)
    if serializer.is_valid():
        user = serializer.validated_data['user']
        refresh = RefreshToken.for_user(user)
        user_data = UserSerializer(user).data

        return Response({
            'refresh': str(refresh),
            'access': str(refresh.access_token),
            'user': user_data,
            'role': user.role
        })
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def get_class_rankings(request):
    class_id = request.GET.get('class_id')
    term = request.GET.get('term')
    academic_year = request.GET.get('academic_year')

    if not all([class_id, term, academic_year]):
        return Response(
            {'error': 'class_id, term, and academic_year are required parameters'},
            status=status.HTTP_400_BAD_REQUEST
        )

    try:
        try:
            class_id_int = int(class_id)
        except ValueError:
            return Response(
                {'error': 'class_id must be a valid integer'},
                status=status.HTTP_400_BAD_REQUEST
            )

        academic_year_obj = None
        try:
            academic_year_obj = AcademicYear.objects.get(id=int(academic_year))
        except (ValueError, AcademicYear.DoesNotExist):
            try:
                academic_year_obj = AcademicYear.objects.get(name=academic_year)
            except AcademicYear.DoesNotExist:
                return Response(
                    {'error': 'academic_year must be a valid ID or name'},
                    status=status.HTTP_400_BAD_REQUEST
                )

        if term not in ['first', 'second', 'third', 'final']:
            return Response(
                {'error': 'term must be one of: first, second, third, final'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Students and parents see rankings only for terms management has made visible
        if request.user.role in ('student', 'parent') and term_is_hidden(academic_year_obj, term):
            return Response(
                {'error': 'Results for this term have not been published yet.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        qs = Class.objects.filter(id=class_id_int)
        if not qs.exists():
            return Response(
                {'error': f'Class with id {class_id} does not exist'},
                status=status.HTTP_404_NOT_FOUND
            )

        user = request.user
        if user.role == 'staff':
            try:
                staff_profile = user.staff_profile
            except Exception:
                return Response(
                    {'error': 'Staff profile not found for current user'},
                    status=status.HTTP_403_FORBIDDEN
                )

            if not qs.filter(class_teacher=staff_profile).exists():
                return Response(
                    {'error': 'You are not the class teacher for this class'},
                    status=status.HTTP_403_FORBIDDEN
                )

        # Use recorded_class when set; fall back to current_class only when recorded_class is NULL
        results = exclude_untaken_optional(Result.objects.filter(
            term=term,
            academic_year=academic_year_obj,
        )).filter(
            Q(recorded_class_id=class_id_int) |
            Q(recorded_class__isnull=True, student__current_class_id=class_id_int)
        ).select_related('student', 'subject', 'academic_year')

        if not results:
            return Response({
                'rankings': [],
                'message': 'No results found for the specified criteria',
                'total_students': 0,
                'class_info': {
                    'class_id': class_id,
                    'term': term,
                    'academic_year': academic_year_obj.name
                }
            })

        student_averages = {}

        for result in results:
            student_id = result.student.id
            student_name = result.student.user.get_full_name()

            if student_id not in student_averages:
                student_averages[student_id] = {
                    'student_id': student_id,
                    'student_name': student_name,
                    'total_weighted_score': 0,
                    'total_max_score': 0,
                    'subject_count': 0,
                    'subjects': []
                }

            subject_data = {
                'subject_name': result.subject.name,
                'ca_total': result.ca_total,
                'exam_score': result.exam_score,
                'marks_obtained': result.marks_obtained,
                'total_marks': result.total_marks,
                'percentage': result.percentage,
                'grade': result.grade
            }

            student_averages[student_id]['subjects'].append(subject_data)
            student_averages[student_id]['total_weighted_score'] += result.marks_obtained
            student_averages[student_id]['total_max_score'] += result.total_marks
            student_averages[student_id]['subject_count'] += 1

        rankings_list = []
        for student_data in student_averages.values():
            if student_data['total_max_score'] > 0:
                average_percentage = (student_data['total_weighted_score'] / student_data['total_max_score']) * 100
                student_data['average_percentage'] = round(average_percentage, 2)
            else:
                student_data['average_percentage'] = 0.0
            rankings_list.append(student_data)

        # The school does not show class positions: no rank is returned and the list is A-Z by name.
        # Students and parents only ever get their own average (their children's, for a parent).
        rankings_list.sort(key=lambda x: (x['student_name'] or '').lower())
        if request.user.role == 'student':
            own = getattr(request.user, 'student_profile', None)
            rankings_list = [r for r in rankings_list if own and r['student_id'] == own.id]
        elif request.user.role == 'parent':
            kids = set(request.user.parent_profile.children.values_list('id', flat=True)) if hasattr(request.user, 'parent_profile') else set()
            rankings_list = [r for r in rankings_list if r['student_id'] in kids]

        return Response({
            'rankings': rankings_list,
            'total_students': len(rankings_list),
            'class_info': {
                'class_id': class_id,
                'term': term,
                'academic_year': academic_year_obj.name
            }
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return Response(
            {'error': f'Failed to calculate rankings: {str(e)}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['GET', 'POST'])
@permission_classes([IsManagementOrAdmin])
def promote_students(request):
    """
    GET  — preview which class each student would move to.
    POST — execute the promotion.

    GET params : from_academic_year (id), to_academic_year (id)
    POST body  : from_academic_year, to_academic_year,
                 repeated_student_ids (list), graduated_student_ids (list)
    """
    from_year_id = request.data.get('from_academic_year') if request.method == 'POST' else request.GET.get('from_academic_year')
    to_year_id   = request.data.get('to_academic_year')   if request.method == 'POST' else request.GET.get('to_academic_year')

    if not from_year_id or not to_year_id:
        return Response(
            {'error': 'from_academic_year and to_academic_year are required'},
            status=status.HTTP_400_BAD_REQUEST
        )

    try:
        from_year = AcademicYear.objects.get(id=from_year_id)
        to_year   = AcademicYear.objects.get(id=to_year_id)
    except AcademicYear.DoesNotExist:
        return Response({'error': 'Academic year not found'}, status=status.HTTP_404_NOT_FOUND)

    students = Student.objects.filter(
        current_class__academic_year=from_year
    ).select_related('user', 'current_class')

    if request.method == 'GET':
        preview = []
        for student in students:
            current_grade = student.current_class.grade if student.current_class else None
            next_grade    = current_grade + 1 if current_grade is not None else None
            next_class    = None
            if next_grade is not None:
                next_class = Class.objects.filter(academic_year=to_year, grade=next_grade).first()

            preview.append({
                'student_id':     student.id,
                'student_name':   student.user.get_full_name(),
                'student_number': student.student_id,
                'current_class':  student.current_class.name if student.current_class else None,
                'current_grade':  current_grade,
                'next_class':     next_class.name if next_class else None,
                'next_class_id':  next_class.id   if next_class else None,
                'can_promote':    next_class is not None,
            })

        return Response({
            'students':  preview,
            'from_year': from_year.name,
            'to_year':   to_year.name,
            'total':     len(preview),
        })

    # POST — execute
    repeated_ids   = set(request.data.get('repeated_student_ids',  []))
    graduated_ids  = set(request.data.get('graduated_student_ids', []))

    promoted         = 0
    repeated         = 0
    graduated        = 0
    no_class_found   = []

    for student in students:
        current_grade = student.current_class.grade if student.current_class else None

        if student.id in graduated_ids:
            student.current_class = None
            student.save()
            graduated += 1

        elif student.id in repeated_ids:
            same_class = Class.objects.filter(academic_year=to_year, grade=current_grade).first()
            if same_class:
                student.current_class = same_class
                student.student_type = StudentType.RETURNING
                student.save()
                repeated += 1
            else:
                no_class_found.append(
                    f"{student.user.get_full_name()} (Grade {current_grade} repeat — no class in {to_year.name})"
                )

        else:
            next_grade = current_grade + 1 if current_grade is not None else None
            if next_grade is not None:
                next_class = Class.objects.filter(academic_year=to_year, grade=next_grade).first()
                if next_class:
                    student.current_class = next_class
                    student.student_type = StudentType.RETURNING
                    student.save()
                    promoted += 1
                else:
                    no_class_found.append(
                        f"{student.user.get_full_name()} (Grade {next_grade} — no class found in {to_year.name})"
                    )
            else:
                no_class_found.append(f"{student.user.get_full_name()} (no current grade)")

    return Response({
        'promoted':       promoted,
        'repeated':       repeated,
        'graduated':      graduated,
        'no_class_found': no_class_found,
        'message':        f'Done: {promoted} promoted, {repeated} repeated, {graduated} graduated.',
    })


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def get_student_term_fee(request):
    """Returns the tuition fee amount for the student's current class and a given academic year."""
    academic_year_id = request.query_params.get('academic_year')
    student_id = request.query_params.get('student_id')  # for parent paying for a child

    try:
        if student_id:
            student = Student.objects.get(id=student_id)
        elif request.user.role == 'student':
            student = request.user.student_profile
        else:
            return Response({'error': 'student_id required'}, status=status.HTTP_400_BAD_REQUEST)

        if not student.current_class:
            return Response({'fee': None, 'reason': 'no_class'})

        grade = student.current_class.grade
        section = student.current_class.section

        if academic_year_id:
            academic_year = AcademicYear.objects.filter(id=academic_year_id).first()
        else:
            academic_year = AcademicYear.objects.filter(is_active=True).first()

        if not academic_year:
            return Response({'fee': None, 'reason': 'no_academic_year'})

        term = request.query_params.get('term')
        fee_structure = _resolve_tuition_fee(student, academic_year, term=term if term in TERMS else None)

        if not fee_structure:
            return Response({'fee': None, 'reason': 'no_fee_structure'})

        return Response({
            'fee': float(fee_structure.amount),
            'grade': grade,
            'section': section,
            'gender': student.gender,
            'department': student.department,
            'student_type': student.student_type,
            'rate_student_type': fee_structure.student_type,
            'rate_section': fee_structure.section,
            'rate_term': fee_structure.term,
            'session_total': float(_session_tuition_total(student, academic_year)),
            'academic_year': academic_year.name,
            'academic_year_id': academic_year.id,
        })
    except Exception as e:
        return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def dashboard_stats(request):
    user = request.user
    stats = {}

    if user.role == 'management' or is_cashier(user):
        # Auto-mark payments from previous (inactive) years as overdue if still pending/partial
        active_year = AcademicYear.objects.filter(is_active=True).first()
        if active_year:
            FeePayment.objects.filter(
                status__in=['pending', 'partial'],
            ).exclude(
                academic_year=active_year
            ).update(status=FeePayment.PaymentStatus.OVERDUE)

        academic_year_id = request.query_params.get('academic_year')
        payment_qs = FeePayment.objects.all()
        if academic_year_id and academic_year_id != 'all':
            payment_qs = payment_qs.filter(academic_year_id=academic_year_id)

        # Total revenue = all paid amounts
        revenue_agg = payment_qs.filter(status='paid').aggregate(total=Sum('amount_paid'))
        total_revenue = float(revenue_agg['total'] or 0)

        # Pending & expected: based on selected year (or active year if "all")
        from django.db.models import Count as DbCount
        calc_year = None
        if academic_year_id and academic_year_id != 'all':
            calc_year = AcademicYear.objects.filter(id=academic_year_id).first()
        else:
            calc_year = active_year  # default to active year for expected calc

        total_expected = 0.0
        if calc_year:
            if calc_year == active_year:
                # Active year: resolve each student's actual rate, including
                # student type, gender, department, and section overrides.
                fee_cache = {}
                active_students = Student.objects.filter(
                    current_class__academic_year=calc_year,
                    current_class__isnull=False,
                ).select_related('current_class')
                for student in active_students:
                    cache_key = (
                        student.current_class.grade,
                        student.current_class.section,
                        student.student_type,
                        student.gender,
                        student.department,
                    )
                    if cache_key not in fee_cache:
                        fee_cache[cache_key] = _session_tuition_total(student, calc_year)
                    total_expected += float(fee_cache[cache_key])
            else:
                # Old year: use recorded_class from results (historical enrolment)
                from django.db.models import Count as RCount
                historical = (
                    Result.objects
                    .filter(academic_year=calc_year, recorded_class__isnull=False)
                    .values('student', 'recorded_class__grade')
                    .distinct()
                )
                # Count distinct students per grade
                grade_counts: dict = {}
                for row in historical:
                    grade = row['recorded_class__grade']
                    if grade not in grade_counts:
                        grade_counts[grade] = set()
                    grade_counts[grade].add(row['student'])
                for grade, students_set in grade_counts.items():
                    session_fee = 0
                    for t in TERMS:
                        rates = FeeStructure.objects.filter(
                            academic_year=calc_year,
                            grade=grade,
                            fee_type=FeeStructure.FeeType.TUITION,
                            student_type=StudentType.NEW,
                            gender='',
                            department='',
                            section='',
                        ).filter(Q(term=t) | Q(term='')).order_by('-term')
                        session_fee += rates.values_list('amount', flat=True).first() or 0
                    total_expected += session_fee * len(students_set)

        paid_in_year = float(
            payment_qs.filter(status='paid').aggregate(total=Sum('amount_paid'))['total'] or 0
        )

        outstanding = max(total_expected - paid_in_year, 0)

        # Determine if the selected year is the active year
        is_active_year = (
            calc_year and active_year and calc_year.id == active_year.id
        ) or (not academic_year_id or academic_year_id == 'all')

        if is_active_year:
            # Current year: outstanding = pending (not overdue yet)
            pending_fees = outstanding
            overdue_amount = float(
                payment_qs.filter(status='overdue').aggregate(total=Sum('total_amount'))['total'] or 0
            )
        else:
            # Old year: everything outstanding is overdue (year has ended)
            pending_fees = 0
            overdue_amount = outstanding

        top_performers = []
        recent_high_results = Result.objects.filter(
            grade__in=['A+', 'A', 'A-']
        ).select_related('student__user').order_by('-upload_date')[:3]

        for result in recent_high_results:
            top_performers.append({
                'id': result.student.id,
                'name': result.student.user.get_full_name(),
                'class': result.student.current_class.name if result.student.current_class else 'N/A',
                'grade': result.grade
            })

        recent_results = Result.objects.select_related(
            'student__user', 'uploaded_by__user', 'subject'
        ).order_by('-upload_date')[:5]

        recent_results_data = []
        for result in recent_results:
            recent_results_data.append({
                'id': result.id,
                'student_name': result.student.user.get_full_name(),
                'subject_name': result.subject.name,
                'grade': result.grade,
                'marks_obtained': result.marks_obtained,
                'total_marks': result.total_marks,
                'term': result.term,
                'academic_year': result.academic_year.name,
                'uploaded_by': result.uploaded_by.user.get_full_name() if result.uploaded_by else 'System'
            })

        stats = {
            'total_students': Student.objects.count(),
            'total_staff': Staff.objects.count(),
            'total_parents': Parent.objects.count(),
            'total_classes': Class.objects.count(),
            'total_subjects': Subject.objects.count(),
            'total_revenue': total_revenue,
            'pending_fees': pending_fees,
            'overdue_amount': overdue_amount,
            'total_expected': total_expected,
            'average_attendance': 85,
            'top_performers': top_performers,
            'recent_results': recent_results_data,
            'pending_fee_payments': FeePayment.objects.filter(status='pending').count(),
            'recent_announcements': Announcement.objects.filter(
                is_active=True, for_management=True
            ).order_by('-created_at')[:5].count()
        }

        if user.role != 'management':
            # The cashier gets the Finance page's numbers, not students' results.
            stats['top_performers'] = []
            stats['recent_results'] = []

    elif user.role == 'staff':
        try:
            staff_profile = user.staff_profile
            try:
                assigned_class = staff_profile.class_teacher
                assigned_classes_count = 1
                students_count = assigned_class.students.count()
            except Exception:
                assigned_classes_count = 0
                students_count = 0

            stats = {
                'assigned_classes': assigned_classes_count,
                'assigned_subjects': staff_profile.subjects.count(),
                'pending_results': 0,
                'students_count': students_count,
                'recent_announcements': Announcement.objects.filter(
                    is_active=True, for_staff=True
                ).order_by('-created_at')[:5].count()
            }
        except Exception:
            stats = {'error': 'Staff profile not found'}

    elif user.role == 'student':
        try:
            student_profile = user.student_profile
            current_class_name = (
                student_profile.current_class.name if student_profile.current_class else None
            )

            academic_year = (
                AcademicYear.objects.filter(is_active=True).first()
                or AcademicYear.objects.order_by('-start_date').first()
            )

            session_pending_fees = 0

            if academic_year and student_profile.current_class:
                session_total_fee = _session_tuition_total(student_profile, academic_year)
                # The rate for the first term not yet fully paid (the last term once all are paid)
                paid_terms = set(FeePayment.objects.filter(
                    student=student_profile, academic_year=academic_year, status='paid'
                ).values_list('term', flat=True))
                next_payable = next((t for t in TERMS if t not in paid_terms), TERMS[-1])
                fee_structure = _resolve_tuition_fee(student_profile, academic_year, term=next_payable)
                per_term_fee = fee_structure.amount if fee_structure else 0

                paid_agg = FeePayment.objects.filter(
                    student=student_profile,
                    academic_year=academic_year,
                ).aggregate(total=Sum('amount_paid'))
                total_paid = paid_agg['total'] or 0

                raw_pending = session_total_fee - total_paid
                session_pending_fees = float(max(raw_pending, 0))

            stats = {
                'current_class': current_class_name,
                'total_results': exclude_untaken_optional(Result.objects.filter(student=student_profile)).exclude(hidden_results_q()).count(),
                'pending_fees': session_pending_fees,
                'per_term_fee': float(per_term_fee) if academic_year and student_profile.current_class else 0,
                'academic_year_id': academic_year.id if academic_year else None,
                'attendance_percentage': 0,
                'recent_announcements': Announcement.objects.filter(
                    is_active=True, for_students=True
                ).order_by('-created_at')[:5].count(),
            }
        except Exception:
            stats = {'error': 'Student profile not found'}

    elif user.role == 'parent':
        try:
            parent_profile = user.parent_profile
            children_count = parent_profile.children.count()
            total_pending_fees = FeePayment.objects.filter(
                student__in=parent_profile.children.all(), status='pending'
            ).count()

            stats = {
                'children_count': children_count,
                'total_pending_fees': total_pending_fees,
                'recent_announcements': Announcement.objects.filter(
                    is_active=True, for_parents=True
                ).order_by('-created_at')[:5].count()
            }
        except Exception:
            stats = {'error': 'Parent profile not found'}

    return Response(stats)


# ==========================================================================
# Admissions — public endpoints
#
# Applicants have no account, so everything below is AllowAny. Access to a
# specific application is gated on knowing the reference, or on matching
# email/phone together with the child's date of birth.
# ==========================================================================


def _open_admission_setting():
    """The admission window for the active academic year, if there is one."""
    return AdmissionSetting.objects.filter(
        academic_year__is_active=True
    ).select_related('academic_year').first()


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def admission_info(request):
    """Public: is admission open, and what does each level cost?"""
    setting = _open_admission_setting()

    if not setting:
        return Response({'is_open': False, 'instructions': '', 'levels': []})

    fees = {fee.level: fee.amount for fee in setting.fees.all()}
    levels = [
        {'value': value, 'label': label, 'fee': float(fees[value])}
        for value, label in ClassLevel.choices
        if value in fees
    ]

    return Response({
        'is_open': setting.accepting_applications,
        'academic_year': setting.academic_year.name,
        'closes_on': setting.closes_on,
        'instructions': setting.instructions,
        'levels': levels,
    })


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def start_application(request):
    """
    Step 1. Creates the application in `pending_payment` and hands back the
    reference plus the amount to charge. The reference exists before payment
    so a dropped connection mid-checkout is always recoverable.
    """
    serializer = ApplicationStartSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    setting = data.pop('_setting')
    fee = data.pop('_fee')

    application = Application.objects.create(
        academic_year=setting.academic_year,
        fee_amount=fee.amount,
        **data
    )

    return Response({
        'reference': application.reference,
        'status': application.status,
        'fee_amount': float(application.fee_amount),
        'full_name': application.full_name,
        'level_display': application.get_level_display(),
        'contact_email': application.contact_email,
        'contact_phone': application.contact_phone,
    }, status=status.HTTP_201_CREATED)


def _mark_application_paid(application, transaction_id, amount, tx_ref=''):
    """Shared by the browser-side verify and the webhook. Idempotent."""
    if application.paid_at:
        return application

    application.transaction_id = str(transaction_id)
    application.tx_ref = tx_ref or application.tx_ref
    application.amount_paid = amount
    application.paid_at = timezone.now()
    if application.status == Application.Status.PENDING_PAYMENT:
        application.status = Application.Status.PAID
    application.save()
    return application


def _verify_with_flutterwave(transaction_id):
    """Ask Flutterwave whether a transaction really succeeded. Returns tx data or None."""
    import requests as http_requests
    from django.conf import settings as django_settings

    secret_key = getattr(django_settings, 'FLUTTERWAVE_SECRET_KEY', '')
    if not secret_key:
        return None

    try:
        response = http_requests.get(
            f'https://api.flutterwave.com/v3/transactions/{transaction_id}/verify',
            headers={'Authorization': f'Bearer {secret_key}'},
            timeout=30,
        )
    except Exception:
        return None

    if response.status_code != 200:
        return None

    payload = response.json()
    if payload.get('status') != 'success':
        return None

    tx_data = payload.get('data', {})
    if tx_data.get('status') not in ['successful', 'completed']:
        return None
    if tx_data.get('currency') != 'NGN':
        return None

    return tx_data


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def verify_application_payment(request):
    """
    Called by the applicant's browser after Flutterwave checkout closes.
    The webhook below is the authoritative path — this one just makes the
    happy case feel instant.
    """
    transaction_id = request.data.get('transaction_id')
    reference = request.data.get('reference')

    if not transaction_id or not reference:
        return Response(
            {'error': 'transaction_id and reference are required'},
            status=status.HTTP_400_BAD_REQUEST
        )

    application = Application.objects.filter(reference=reference).first()
    if not application:
        return Response({'error': 'Application not found'}, status=status.HTTP_404_NOT_FOUND)

    # Already settled, most likely by the webhook getting there first.
    if application.paid_at:
        return Response(ApplicationSerializer(application, context={'request': request}).data)

    tx_data = _verify_with_flutterwave(transaction_id)
    if not tx_data:
        return Response(
            {'error': 'Transaction could not be verified'},
            status=status.HTTP_400_BAD_REQUEST
        )

    verified_amount = float(tx_data.get('amount', 0))
    if abs(verified_amount - float(application.fee_amount)) > 1:
        return Response(
            {'error': 'Amount paid does not match the application fee'},
            status=status.HTTP_400_BAD_REQUEST
        )

    _mark_application_paid(
        application, transaction_id, verified_amount, tx_data.get('tx_ref', '')
    )
    return Response(ApplicationSerializer(application, context={'request': request}).data)


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def application_payment_webhook(request):
    """
    Flutterwave calls this server-to-server. This is what makes a lost
    connection survivable: the payment lands here regardless of whether the
    applicant's browser ever made it back to the site.
    """
    from django.conf import settings as django_settings

    webhook_hash = getattr(django_settings, 'FLUTTERWAVE_WEBHOOK_HASH', '')
    if webhook_hash and request.headers.get('verif-hash', '') != webhook_hash:
        return Response({'error': 'Invalid webhook signature'}, status=status.HTTP_401_UNAUTHORIZED)

    data = request.data
    if data.get('event') != 'charge.completed':
        return Response({'status': 'ignored'})

    tx_data = data.get('data', {})
    if tx_data.get('status') not in ['successful', 'completed']:
        return Response({'status': 'ignored'})
    if tx_data.get('currency') != 'NGN':
        return Response({'status': 'ignored'})

    transaction_id = tx_data.get('id')
    tx_ref = tx_data.get('tx_ref', '')

    if not transaction_id:
        return Response({'error': 'No transaction ID'}, status=status.HTTP_400_BAD_REQUEST)

    if Application.objects.filter(transaction_id=str(transaction_id)).exists():
        return Response({'status': 'already_recorded'})

    # The frontend sets tx_ref to the application reference at checkout.
    application = Application.objects.filter(reference=tx_ref).first()
    if not application:
        # Not an admission payment — the fee-payment webhook handles those.
        return Response({'status': 'ignored'})

    verified = _verify_with_flutterwave(transaction_id)
    if not verified:
        return Response({'status': 'verification_failed'})

    _mark_application_paid(
        application, transaction_id, float(verified.get('amount', 0)), tx_ref
    )
    return Response({'status': 'recorded'})


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def lookup_application(request):
    """
    Return to a form later. Email or phone, plus the child's date of birth —
    the DOB keeps someone who merely knows a phone number from pulling up
    another family's details. Siblings share contacts but differ by DOB.
    """
    identifier = (request.data.get('identifier') or '').strip()
    date_of_birth = request.data.get('date_of_birth')

    if not identifier or not date_of_birth:
        return Response(
            {'error': "Enter the email or phone number used to apply, along with the date of birth."},
            status=status.HTTP_400_BAD_REQUEST
        )

    applications = Application.objects.filter(
        Q(contact_email__iexact=identifier) | Q(contact_phone=identifier),
        date_of_birth=date_of_birth,
    ).order_by('-created_at')

    if not applications.exists():
        return Response(
            {'error': 'No application found for those details. Check the email or phone number and try again.'},
            status=status.HTTP_404_NOT_FOUND
        )

    results = [{
        'reference': app.reference,
        'full_name': app.full_name,
        'level_display': app.get_level_display(),
        'status': app.status,
        'status_display': app.get_status_display(),
        'is_paid': app.is_paid,
        'fee_amount': float(app.fee_amount),
        'missing_fields': app.missing_fields(),
        'can_print': bool(app.submitted_at),
    } for app in applications]

    return Response({'applications': results})


def _get_application_or_error(reference):
    application = Application.objects.filter(reference=reference).first()
    if not application:
        return None, Response(
            {'error': 'Application not found'}, status=status.HTTP_404_NOT_FOUND
        )
    return application, None


@api_view(['GET'])
@permission_classes([permissions.AllowAny])
def application_detail(request, reference):
    """Fetch one application by reference — used by the form and the printable page."""
    application, error = _get_application_or_error(reference)
    if error:
        return error
    return Response(ApplicationSerializer(application, context={'request': request}).data)


@api_view(['PATCH'])
@permission_classes([permissions.AllowAny])
def save_application_form(request, reference):
    """
    Autosave. Only works once the fee is paid, and locks after submission so a
    printed form cannot be edited out from under management.
    """
    application, error = _get_application_or_error(reference)
    if error:
        return error

    if not application.is_paid:
        return Response(
            {'error': 'The application fee has not been paid yet.'},
            status=status.HTTP_402_PAYMENT_REQUIRED
        )

    if application.submitted_at:
        return Response(
            {'error': 'This application has already been submitted and can no longer be edited.'},
            status=status.HTTP_409_CONFLICT
        )

    serializer = ApplicationFormSerializer(application, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()

    application.refresh_from_db()
    return Response({
        'saved_at': application.last_saved_at,
        'missing_fields': application.missing_fields(),
    })


@api_view(['POST'])
@permission_classes([permissions.AllowAny])
def submit_application(request, reference):
    """Final submit — refuses while any required field is still blank."""
    application, error = _get_application_or_error(reference)
    if error:
        return error

    if not application.is_paid:
        return Response(
            {'error': 'The application fee has not been paid yet.'},
            status=status.HTTP_402_PAYMENT_REQUIRED
        )

    if application.submitted_at:
        return Response(ApplicationSerializer(application, context={'request': request}).data)

    missing = application.missing_fields()
    if missing:
        return Response(
            {'error': 'Some required fields are still empty.', 'missing_fields': missing},
            status=status.HTTP_400_BAD_REQUEST
        )

    application.status = Application.Status.SUBMITTED
    application.submitted_at = timezone.now()
    application.save()

    return Response(ApplicationSerializer(application, context={'request': request}).data)


# ==========================================================================
# Admissions — management endpoints
# ==========================================================================


class AdmissionSettingViewSet(viewsets.ModelViewSet):
    """Open/close the admission window and set the fee for each level."""
    queryset = AdmissionSetting.objects.select_related('academic_year').prefetch_related('fees')
    serializer_class = AdmissionSettingSerializer
    permission_classes = [IsManagementOrAdmin]

    @action(detail=True, methods=['put'])
    def fees(self, request, pk=None):
        """
        Replace the whole fee table in one call. Body: {"fees": [{"level": 7,
        "amount": "15000"}, ...]}. Levels left out become unavailable to apply to.
        """
        setting = self.get_object()
        rows = request.data.get('fees', [])

        if not isinstance(rows, list):
            return Response(
                {'error': 'fees must be a list'}, status=status.HTTP_400_BAD_REQUEST
            )

        valid_levels = {value for value, _ in ClassLevel.choices}
        cleaned = []
        for row in rows:
            level = row.get('level')
            amount = row.get('amount')
            if level not in valid_levels:
                return Response(
                    {'error': f'Unknown class level: {level}'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            try:
                amount = float(amount)
            except (TypeError, ValueError):
                return Response(
                    {'error': f'Invalid amount for level {level}'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            if amount < 0:
                return Response(
                    {'error': f'Amount for level {level} cannot be negative'},
                    status=status.HTTP_400_BAD_REQUEST
                )
            cleaned.append({'level': level, 'amount': amount})

        setting.fees.all().delete()
        AdmissionFee.objects.bulk_create([
            AdmissionFee(setting=setting, level=row['level'], amount=row['amount'])
            for row in cleaned
        ])

        setting.refresh_from_db()
        return Response(AdmissionSettingSerializer(setting).data)


class ApplicationViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Management review of admission applications. Read-only plus a decision
    action — nobody edits an applicant's answers on their behalf.
    """
    queryset = Application.objects.select_related('academic_year', 'decided_by')
    permission_classes = [IsManagementOrAdmin]

    def get_serializer_class(self):
        if self.action == 'list':
            return ApplicationListSerializer
        return ApplicationSerializer

    def get_queryset(self):
        queryset = super().get_queryset()
        params = self.request.query_params

        status_filter = params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        level = params.get('level')
        if level:
            queryset = queryset.filter(level=level)

        academic_year = params.get('academic_year')
        if academic_year:
            queryset = queryset.filter(academic_year_id=academic_year)

        search = params.get('search')
        if search:
            queryset = queryset.filter(
                Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
                | Q(reference__icontains=search)
                | Q(contact_phone__icontains=search)
                | Q(contact_email__icontains=search)
            )

        return queryset

    @action(detail=True, methods=['post'])
    def decision(self, request, pk=None):
        """Record an admit / waitlist / reject decision, or send it back to review."""
        application = self.get_object()
        decision = request.data.get('decision')

        allowed = [
            Application.Status.UNDER_REVIEW,
            Application.Status.ADMITTED,
            Application.Status.WAITLISTED,
            Application.Status.REJECTED,
        ]
        if decision not in allowed:
            return Response(
                {'error': f'decision must be one of: {", ".join(allowed)}'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if not application.submitted_at:
            return Response(
                {'error': 'This application has not been submitted yet.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        application.status = decision
        application.decision_note = request.data.get('note', '')
        application.decided_by = request.user
        application.decided_at = timezone.now()
        application.save()

        return Response(ApplicationSerializer(application, context={'request': request}).data)

    @action(detail=False, methods=['get'])
    def stats(self, request):
        """Counts per status for the dashboard cards."""
        queryset = self.get_queryset()
        counts = {
            row['status']: row['total']
            for row in queryset.values('status').annotate(total=Count('id'))
        }

        return Response({
            'total': queryset.count(),
            'by_status': {
                value: counts.get(value, 0) for value, _ in Application.Status.choices
            },
            'total_collected': float(
                queryset.aggregate(total=Sum('amount_paid'))['total'] or 0
            ),
        })
