from rest_framework import serializers
from django.contrib.auth import authenticate
from django.db import models
from .models import (
    User, AcademicYear, Class, Subject, Student, Staff, Parent,
    Result, FeeStructure, FeePayment, StaffSalary, Announcement, Attendance,
    AdmissionSetting, AdmissionFee, Application, ClassLevel, PaymentEntry, get_today, score_limits_for_grade
)


class UserSerializer(serializers.ModelSerializer):
    """Serializer for User model"""
    full_name = serializers.SerializerMethodField()
    profile = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'first_name', 'last_name', 'full_name',
            'role', 'phone_number', 'date_of_birth', 'address', 'profile',
            'password',
        ]
        read_only_fields = ['id', 'full_name', 'profile']
        extra_kwargs = {
            # Password is write-only. Frontend sends it on create; on update it's optional.
            'password': {'write_only': True, 'required': False},
            'email': {'required': False},  # Email is optional
        }

    def get_full_name(self, obj):
        return obj.get_full_name()

    def validate_role(self, value):
        """Only management/admin may set or change a role. Without this, anyone
        logged in could PATCH their own profile to role='management'."""
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        privileged = bool(user and user.is_authenticated and user.role in ('admin', 'management'))
        current = self.instance.role if self.instance is not None else None
        if not privileged and value != current:
            raise serializers.ValidationError('You are not allowed to change roles.')
        return value

    def get_profile(self, obj):
        profile = obj.get_profile()
        if profile:
            if obj.role == 'student':
                return {
                    'id': profile.id,
                    'student_id': profile.student_id,
                    'current_class': profile.current_class.name if profile.current_class else None,
                    'current_class_id': profile.current_class.id if profile.current_class else None,
                    'gender': profile.gender,
                    'department': profile.department,
                    'admission_date': profile.admission_date,
                }
            elif obj.role == 'staff':
                return {
                    'id': profile.id,
                    'staff_id': profile.staff_id,
                    'designation': profile.designation,
                    'joining_date': profile.joining_date,
                }
            elif obj.role == 'parent':
                return {
                    'id': profile.id,
                    'parent_id': profile.parent_id,
                    'children_count': profile.children.count(),
                }
        return None

    def create(self, validated_data):
        password = validated_data.pop('password', None)
        user = super().create(validated_data)
        if password:
            user.set_password(password)
            user.save()
        return user

    def update(self, instance, validated_data):
        password = validated_data.pop('password', None)
        user = super().update(instance, validated_data)
        if password:
            user.set_password(password)
            user.save()
        return user


class LoginSerializer(serializers.Serializer):
    """Serializer for user login"""
    username = serializers.CharField(required=True)
    password = serializers.CharField(required=True, write_only=True)

    def validate(self, attrs):
        username = attrs.get('username')
        password = attrs.get('password')

        if username and password:
            user = authenticate(username=username, password=password)
            if not user:
                raise serializers.ValidationError('Invalid credentials')
            if not user.is_active:
                raise serializers.ValidationError('User account is disabled')
            attrs['user'] = user
            return attrs
        raise serializers.ValidationError('Must include username and password')


class AcademicYearSerializer(serializers.ModelSerializer):
    """Serializer for AcademicYear model"""

    class Meta:
        model = AcademicYear
        fields = '__all__'


class SubjectSerializer(serializers.ModelSerializer):
    """Serializer for Subject model"""

    class Meta:
        model = Subject
        fields = '__all__'

    def validate_code(self, value):
        # Store empty string as None to avoid unique constraint violations
        if value == '' or value is None:
            return None
        return value


class ClassSerializer(serializers.ModelSerializer):
    """Serializer for Class model"""
    academic_year_name = serializers.CharField(source='academic_year.name', read_only=True)
    class_teacher_name = serializers.SerializerMethodField()
    co_class_teacher_name = serializers.SerializerMethodField()

    class Meta:
        model = Class
        fields = '__all__'

    def get_class_teacher_name(self, obj):
        if obj.class_teacher:
            return obj.class_teacher.user.get_full_name()
        return None

    def get_co_class_teacher_name(self, obj):
        if obj.co_class_teacher:
            return obj.co_class_teacher.user.get_full_name()
        return None


class StudentSerializer(serializers.ModelSerializer):
    """Serializer for Student model"""
    user_details = UserSerializer(source='user', read_only=True)
    current_class_name = serializers.CharField(source='current_class.name', read_only=True)
    parents_count = serializers.SerializerMethodField()

    class Meta:
        model = Student
        fields = '__all__'

    def get_parents_count(self, obj):
        # len() on .all() uses the prefetched parents; .count() would query per student.
        return len(obj.parents.all())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Remove user_details to avoid circular reference when used in nested serialization
        if hasattr(self, 'parent') and isinstance(self.parent, serializers.Serializer):
            self.fields.pop('user_details', None)


class StaffSerializer(serializers.ModelSerializer):
    """Serializer for Staff model"""
    user_details = UserSerializer(source='user', read_only=True)
    subjects_count = serializers.SerializerMethodField()
    assigned_classes = serializers.SerializerMethodField()
    has_signature = serializers.SerializerMethodField()

    class Meta:
        model = Staff
        fields = '__all__'
        # Uploaded through POST /staff/<id>/signature/ so it is validated and resized.
        read_only_fields = ['signature']

    def get_has_signature(self, obj):
        return bool(obj.signature)

    def get_subjects_count(self, obj):
        return len(obj.subjects.all())  # prefetched in the list view

    def get_assigned_classes(self, obj):
        """
        Return classes this staff is assigned to.

        - If `class_teacher` OneToOne exists, wrap it in a list.
        - If there is no related class, return an empty list instead of raising.
        """
        classes = []
        try:
            if obj.class_teacher:
                classes.append(obj.class_teacher)
        except Staff.class_teacher.RelatedObjectDoesNotExist:  # type: ignore[attr-defined]
            pass
        classes.extend(obj.co_classes.all())
        return [ClassSerializer(c).data for c in classes]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Remove user_details to avoid circular reference when used in nested serialization
        if hasattr(self, 'parent') and isinstance(self.parent, serializers.Serializer):
            self.fields.pop('user_details', None)


class ParentSerializer(serializers.ModelSerializer):
    """Serializer for Parent model"""
    user_details = UserSerializer(source='user', read_only=True)
    children_count = serializers.SerializerMethodField()
    children_details = serializers.SerializerMethodField()
    parent_id = serializers.CharField(required=False, allow_blank=True, default='')

    class Meta:
        model = Parent
        fields = '__all__'

    def get_children_count(self, obj):
        return len(obj.children.all())

    def get_children_details(self, obj):
        children = []
        for student in obj.children.all():
            children.append({
                'id': student.id,
                'student_id': student.student_id,
                'current_class_name': student.current_class.name if student.current_class else None,
                'current_class_id': student.current_class.id if student.current_class else None,
                'user_details': {
                    'id': student.user.id,
                    'first_name': student.user.first_name,
                    'last_name': student.user.last_name,
                    'email': student.user.email,
                    'phone_number': student.user.phone_number,
                }
            })
        return children

    def update(self, instance, validated_data):
        # Handle ManyToMany children field explicitly
        children = validated_data.pop('children', None)
        instance = super().update(instance, validated_data)
        if children is not None:
            instance.children.set(children)
        return instance

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Remove user_details to avoid circular reference when used in nested serialization
        if hasattr(self, 'parent') and isinstance(self.parent, serializers.Serializer):
            self.fields.pop('user_details', None)


class ResultSerializer(serializers.ModelSerializer):
    """Serializer for Result model"""
    student_name = serializers.SerializerMethodField()
    subject_name = serializers.CharField(source='subject.name', read_only=True)
    academic_year_name = serializers.CharField(source='academic_year.name', read_only=True)
    uploaded_by_name = serializers.SerializerMethodField()
    ca_total = serializers.ReadOnlyField()
    percentage = serializers.ReadOnlyField()
    payment_status = serializers.SerializerMethodField()
    class_name = serializers.SerializerMethodField()
    class_id = serializers.SerializerMethodField()
    class_grade = serializers.SerializerMethodField()

    class Meta:
        model = Result
        fields = [
            'id', 'student', 'student_name', 'subject', 'subject_name',
            'academic_year', 'academic_year_name', 'term', 'recorded_class',
            'payment_status', 'class_name', 'class_id', 'class_grade',
            'ca1_score', 'ca2_score', 'ca3_score', 'ca4_score', 'ca_total',
            'exam_score', 'marks_obtained', 'total_marks', 'percentage',
            'grade', 'remarks', 'uploaded_by', 'uploaded_by_name', 'upload_date'
        ]
        read_only_fields = ['marks_obtained', 'total_marks', 'grade', 'ca_total', 'percentage', 'uploaded_by', 'upload_date']

    def get_uploaded_by_name(self, obj):
        if obj.uploaded_by:
            return obj.uploaded_by.user.get_full_name()
        return None

    def get_student_name(self, obj):
        """Get the student's full name"""
        try:
            user = obj.student.user
            first_name = user.first_name or ''
            last_name = user.last_name or ''
            if first_name or last_name:
                return f"{first_name} {last_name}".strip()
            return user.username
        except:
            return f"Student {obj.student.id}"

    def get_payment_status(self, obj):
        """Check if fees are paid for this result's term and academic year"""
        paid_keys = self.context.get('paid_keys')
        if paid_keys is not None:  # the list view looked them all up in one query
            return (obj.student_id, obj.academic_year_id, obj.term) in paid_keys
        from .models import FeePayment
        return FeePayment.objects.filter(
            student=obj.student,
            academic_year=obj.academic_year,
            term=obj.term,
            status='paid'
        ).exists()

    def get_class_name(self, obj):
        """Get the class name for this result"""
        if obj.recorded_class:
            return obj.recorded_class.name
        # Fallback to student's current class for existing records
        elif obj.student.current_class:
            return obj.student.current_class.name
        return None

    def get_class_id(self, obj):
        """Get the class ID for this result"""
        if obj.recorded_class:
            return str(obj.recorded_class.id)
        # Fallback to student's current class for existing records
        elif obj.student.current_class:
            return str(obj.student.current_class.id)
        return None

    def get_class_grade(self, obj):
        """The class level (e.g. -1 for Nursery 2, 10 for SS 1), so screens know which score scheme applies."""
        klass = obj.recorded_class or (obj.student.current_class if obj.student_id else None)
        return klass.grade if klass else None

    SCORE_LABELS = {'ca1_score': 'CA1', 'ca2_score': 'CA2', 'ca3_score': 'CA3', 'exam_score': 'Exam'}

    def validate(self, attrs):
        """
        The highest mark depends on the class: Pre-Nursery to Nursery 2 use
        20 / 20 / no CA3 / 60, every other class 10 / 10 / 10 / 70 (both total 100).
        """
        student = attrs.get('student') or (self.instance.student if self.instance else None)
        klass = (
            attrs.get('recorded_class')
            or (self.instance.recorded_class if self.instance else None)
            or (student.current_class if student else None)
        )
        limits = score_limits_for_grade(klass.grade if klass else None)
        errors = {}
        for field, label in self.SCORE_LABELS.items():
            value = attrs.get(field)
            if value is None:
                continue
            maximum = limits[field]
            if maximum == 0 and value != 0:
                errors[field] = f"{label} is not used for this class"
            elif value < 0 or value > maximum:
                errors[field] = f"{label} score must be between 0 and {maximum}"
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class FeeStructureSerializer(serializers.ModelSerializer):
    """Serializer for FeeStructure model"""
    academic_year_name = serializers.CharField(source='academic_year.name', read_only=True)

    class Meta:
        model = FeeStructure
        fields = '__all__'


class FeePaymentSerializer(serializers.ModelSerializer):
    """Serializer for FeePayment model"""
    student_name = serializers.CharField(source='student.user.get_full_name', read_only=True)
    fee_type_name = serializers.CharField(source='fee_structure.fee_type', read_only=True)
    academic_year_name = serializers.CharField(source='academic_year.name', read_only=True)

    class Meta:
        model = FeePayment
        fields = '__all__'
        # Disable DRF's automatic UniqueTogetherValidator so we can
        # handle cumulative part-payments per (student, academic_year, term)
        # in the view logic without serializer-level 400 errors.
        validators = []


class StaffSalarySerializer(serializers.ModelSerializer):
    """Serializer for StaffSalary model"""
    staff_name = serializers.CharField(source='staff.user.get_full_name', read_only=True)
    staff_staff_id = serializers.CharField(source='staff.staff_id', read_only=True)
    academic_year_name = serializers.CharField(source='academic_year.name', read_only=True)
    month_display = serializers.CharField(source='get_month_display', read_only=True)

    class Meta:
        model = StaffSalary
        fields = '__all__'


class AnnouncementSerializer(serializers.ModelSerializer):
    """Serializer for Announcement model"""
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = Announcement
        fields = '__all__'
        read_only_fields = ['created_by', 'created_at']


class AttendanceSerializer(serializers.ModelSerializer):
    """Serializer for Attendance model"""
    student_name = serializers.CharField(source='student.user.get_full_name', read_only=True)
    class_name = serializers.CharField(source='class_period.name', read_only=True)
    marked_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Attendance
        fields = '__all__'

    def get_marked_by_name(self, obj):
        if obj.marked_by:
            return obj.marked_by.user.get_full_name()
        return None


class AdmissionFeeSerializer(serializers.ModelSerializer):
    """Serializer for AdmissionFee model"""
    level_display = serializers.CharField(source='get_level_display', read_only=True)

    class Meta:
        model = AdmissionFee
        fields = ['id', 'setting', 'level', 'level_display', 'amount']
        read_only_fields = ['setting']


class AdmissionSettingSerializer(serializers.ModelSerializer):
    """Serializer for AdmissionSetting model"""
    fees = AdmissionFeeSerializer(many=True, read_only=True)
    academic_year_name = serializers.CharField(source='academic_year.name', read_only=True)
    accepting_applications = serializers.BooleanField(read_only=True)

    class Meta:
        model = AdmissionSetting
        fields = [
            'id', 'academic_year', 'academic_year_name', 'is_open', 'closes_on',
            'instructions', 'fees', 'accepting_applications', 'updated_at',
        ]


class ApplicationStartSerializer(serializers.Serializer):
    """
    Step 1 — the little bit collected before payment. Nothing is written until
    the level has a fee and the admission window is actually open.
    """
    first_name = serializers.CharField(max_length=100)
    last_name = serializers.CharField(max_length=100)
    date_of_birth = serializers.DateField()
    contact_email = serializers.EmailField(required=False, allow_blank=True)
    contact_phone = serializers.CharField(max_length=15)
    level = serializers.ChoiceField(choices=ClassLevel.choices)

    def validate(self, attrs):
        setting = AdmissionSetting.objects.filter(
            academic_year__is_active=True
        ).select_related('academic_year').first()

        if not setting or not setting.accepting_applications:
            raise serializers.ValidationError('Admissions are not currently open.')

        fee = setting.fees.filter(level=attrs['level']).first()
        if not fee:
            raise serializers.ValidationError(
                'No application fee has been set for the selected class.'
            )

        if attrs['date_of_birth'] > get_today():
            raise serializers.ValidationError({'date_of_birth': 'Date of birth cannot be in the future.'})

        attrs['_setting'] = setting
        attrs['_fee'] = fee
        return attrs


class ApplicationFormSerializer(serializers.ModelSerializer):
    """
    Step 2 — the full form. Only the after-payment fields are writable; the
    identity and payment fields are locked once the fee is paid.
    """

    class Meta:
        model = Application
        fields = [
            'middle_name', 'gender', 'nationality', 'state_of_origin', 'lga',
            'religion', 'home_address', 'blood_group', 'genotype', 'medical_info',
            'previous_school', 'previous_class', 'reason_for_leaving',
            'guardian_name', 'guardian_relationship', 'guardian_phone',
            'guardian_email', 'guardian_occupation', 'guardian_address',
            'father_phone', 'mother_phone',
            'agrees_to_school_authority', 'confirms_rules_read',
            'passport_photo',
        ]


class ApplicationSerializer(serializers.ModelSerializer):
    """Full read serializer — used for the printable form and management review."""
    full_name = serializers.CharField(read_only=True)
    level_display = serializers.CharField(source='get_level_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    academic_year_name = serializers.CharField(source='academic_year.name', read_only=True)
    missing_fields = serializers.SerializerMethodField()
    decided_by_name = serializers.SerializerMethodField()

    class Meta:
        model = Application
        fields = '__all__'
        read_only_fields = [
            'reference', 'status', 'fee_amount', 'transaction_id', 'tx_ref',
            'amount_paid', 'paid_at', 'created_at', 'submitted_at',
            'decided_by', 'decided_at',
        ]

    def get_missing_fields(self, obj):
        return obj.missing_fields()

    def get_decided_by_name(self, obj):
        return obj.decided_by.get_full_name() if obj.decided_by else None


class ApplicationListSerializer(serializers.ModelSerializer):
    """Trimmed serializer for the management list view."""
    full_name = serializers.CharField(read_only=True)
    level_display = serializers.CharField(source='get_level_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = Application
        fields = [
            'id', 'reference', 'full_name', 'level', 'level_display',
            'status', 'status_display', 'contact_phone', 'contact_email',
            'amount_paid', 'paid_at', 'submitted_at', 'created_at',
        ]

class PaymentEntrySerializer(serializers.ModelSerializer):
    """One receipt line: who paid how much, when, and what is still owed on that term."""
    receipt_number = serializers.ReadOnlyField()
    student_pk = serializers.IntegerField(source='payment.student_id', read_only=True)
    student_id = serializers.CharField(source='payment.student.student_id', read_only=True)
    student_name = serializers.SerializerMethodField()
    class_name = serializers.SerializerMethodField()
    term = serializers.CharField(source='payment.term', read_only=True)
    academic_year_name = serializers.CharField(source='payment.academic_year.name', read_only=True, default='')
    total_fee = serializers.DecimalField(source='payment.total_amount', max_digits=10, decimal_places=2, read_only=True)
    status = serializers.CharField(source='payment.status', read_only=True)
    recorded_by_name = serializers.SerializerMethodField()
    paid_to_date = serializers.SerializerMethodField()
    balance = serializers.SerializerMethodField()

    class Meta:
        model = PaymentEntry
        fields = [
            'id', 'receipt_number', 'amount', 'method', 'reference', 'created_at',
            'student_pk', 'student_id', 'student_name', 'class_name', 'term', 'academic_year_name',
            'total_fee', 'status', 'recorded_by_name', 'paid_to_date', 'balance',
        ]

    def get_student_name(self, obj):
        user = obj.payment.student.user
        return user.get_full_name() or user.username

    def get_class_name(self, obj):
        cls = obj.payment.student.current_class
        return cls.name if cls else ''

    def get_recorded_by_name(self, obj):
        user = obj.recorded_by
        if not user:
            return 'Online / system'
        return user.get_full_name() or user.username

    def get_paid_to_date(self, obj):
        # Supplied by the view in bulk (context) to avoid a query per row.
        lookup = self.context.get('paid_to_date')
        if lookup is not None and obj.pk in lookup:
            return lookup[obj.pk]
        earlier = PaymentEntry.objects.filter(payment=obj.payment).filter(
            models.Q(created_at__lt=obj.created_at) | models.Q(created_at=obj.created_at, id__lte=obj.id)
        )
        return sum((e.amount for e in earlier), 0)

    def get_balance(self, obj):
        return max(obj.payment.total_amount - self.get_paid_to_date(obj), 0)
