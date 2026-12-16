from django.conf import settings
from django.db import models


class Tenant(models.Model):
    name = models.CharField(max_length=200)

    def __str__(self):
        return self.name


class OnboardingRequest(models.Model):
    ORGANIZATION_CHOICES = [("brand", "Brand / Perusahaan"), ("government", "Pemerintah / Instansi Publik")]

    organization_type = models.CharField(max_length=20, choices=ORGANIZATION_CHOICES)
    organization_name = models.CharField(max_length=200)
    contact_name = models.CharField(max_length=150)
    work_email = models.EmailField()
    phone = models.CharField(max_length=30)
    role = models.CharField(max_length=120)
    monitoring_goal = models.TextField()
    platforms = models.CharField(max_length=300, blank=True)
    team_size = models.CharField(max_length=50, blank=True)
    consent = models.BooleanField(default=False)
    status = models.CharField(max_length=30, default="new")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.organization_name} — {self.get_organization_type_display()}"


class Project(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="projects")
    name = models.CharField(max_length=200)
    collect_comments = models.BooleanField(default=False, db_default=False)
    comment_posts_per_run = models.PositiveSmallIntegerField(default=10, db_default=10)
    comments_per_post = models.PositiveSmallIntegerField(default=25, db_default=25)

    def __str__(self):
        return self.name


class Platform(models.Model):
    METHOD_APIFY = "apify"
    METHOD_INTERNAL = "internal"
    METHOD_CHOICES = [(METHOD_APIFY, "Apify"), (METHOD_INTERNAL, "Internal")]

    CHANNEL_NEWS = "news"
    CHANNEL_SOCIAL = "social"
    CHANNEL_OTHER = "other"
    CHANNEL_CHOICES = [
        (CHANNEL_NEWS, "Media Online"),
        (CHANNEL_SOCIAL, "Media Sosial"),
        (CHANNEL_OTHER, "Sumber Lain"),
    ]

    slug = models.SlugField(unique=True)
    display_name = models.CharField(max_length=100)
    brand_color = models.CharField(max_length=7, default="#0E7C86")
    method = models.CharField(max_length=20, choices=METHOD_CHOICES, default=METHOD_INTERNAL)
    channel_type = models.CharField(
        max_length=20, choices=CHANNEL_CHOICES, default=CHANNEL_OTHER
    )

    def __str__(self):
        return self.display_name


class Province(models.Model):
    name = models.CharField(max_length=100, unique=True)
    population_online = models.PositiveIntegerField(default=0)
    # F-07. Other spellings people actually write: "DIY" for "DI Yogyakarta",
    # "Jateng" for "Jawa Tengah". Kept as tenant-editable data rather than a
    # constant in `analytics.location` because no rule derives these — they are
    # conventions, and the code has no business inventing them.
    aliases = models.JSONField(default=list, blank=True)

    def __str__(self):
        return self.name


class Regency(models.Model):
    province = models.ForeignKey(Province, on_delete=models.CASCADE, related_name="regencies")
    name = models.CharField(max_length=100)
    # See `Province.aliases`. A regency needs its own because "KP" and "Kulonprogo"
    # are used in the same posts that never spell the name out.
    aliases = models.JSONField(default=list, blank=True)

    class Meta:
        verbose_name_plural = "regencies"
        unique_together = ("province", "name")

    def __str__(self):
        return f"{self.name}, {self.province.name}"


class PagePermission(models.Model):
    """One cell of the runtime-editable role × page access matrix (FR-1A)."""

    role = models.CharField(max_length=20)
    page = models.CharField(max_length=50)
    can_access = models.BooleanField(default=False)
    updated_by = models.CharField(max_length=150, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("role", "page")
        ordering = ["page", "role"]

    def __str__(self):
        return f"{self.role} × {self.page} = {'izin' if self.can_access else 'tolak'}"


class AnalystProfile(models.Model):
    ROLE_SUPER_ADMIN = "super_admin"
    ROLE_TENANT_ADMIN = "tenant_admin"
    ROLE_ANALYST = "analyst"
    ROLE_VIEWER = "viewer"
    ROLE_CHOICES = [
        (ROLE_SUPER_ADMIN, "Platform Super Admin"),
        (ROLE_TENANT_ADMIN, "Tenant Admin"),
        (ROLE_ANALYST, "Analis"),
        (ROLE_VIEWER, "Peninjau"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="analyst_profile"
    )
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="analysts")
    project = models.ForeignKey(
        "core.Project",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="analysts",
    )
    role_label = models.CharField(max_length=100, default="Analis Humas")
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_ANALYST)

    @property
    def has_political_monitoring_permission(self):
        """Derived from the governance permission record — never stored separately.

        A stored duplicate could drift out of sync with the grant that is actually
        enforced (FR-29.1) and revoked (FR-29.4), which would let this profile
        display "allowed" while access is in fact denied.
        """
        from apps.governance.models import PoliticalMonitoringPermission

        return PoliticalMonitoringPermission.objects.filter(
            user=self.user, active=True
        ).exists()

    @property
    def is_super_admin(self):
        return self.role == self.ROLE_SUPER_ADMIN

    @property
    def is_tenant_admin(self):
        return self.role == self.ROLE_TENANT_ADMIN

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.role_label})"
