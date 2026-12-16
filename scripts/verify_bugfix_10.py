#!/usr/bin/env python
"""
Verification script for BUG-01 and BUG-02 fixes.
Run after migrations to verify fixes are deployed correctly.
"""

from django.core.management import call_command
from apps.core.models import AnalystProfile
from apps.analytics.models import Alert


def verify_bug_01_resolved_at_field():
    """Verify BUG-01: resolved_at field exists on Alert model."""
    try:
        field = Alert._meta.get_field('resolved_at')
        print("✓ BUG-01 FIX: resolved_at field exists")
        print(f"  - Type: {field.get_internal_type()}")
        print(f"  - Null: {field.null}")
        print(f"  - Indexed: {field.db_index}")
        return True
    except Exception as e:
        print(f"✗ BUG-01 FIX MISSING: {e}")
        return False


def verify_bug_02_project_field():
    """Verify BUG-02: project field exists on AnalystProfile model."""
    try:
        field = AnalystProfile._meta.get_field('project')
        print("✓ BUG-02 FIX: project field exists on AnalystProfile")
        print(f"  - Type: {field.get_internal_type()}")
        print(f"  - Null: {field.null}")
        return True
    except Exception as e:
        print(f"✗ BUG-02 FIX MISSING: {e}")
        return False


def verify_project_assignments():
    """Verify all profiles have project assigned (required for BUG-02)."""
    unassigned = AnalystProfile.objects.filter(project__isnull=True).count()
    total = AnalystProfile.objects.count()
    
    if unassigned == 0:
        print(f"✓ All {total} analyst profiles have project assigned")
        return True
    else:
        print(f"✗ WARNING: {unassigned}/{total} profiles missing project assignment")
        print("  Run manual backfill before production deployment")
        return False


if __name__ == '__main__':
    import django
    import sys
    import os
    
    # Setup Django
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'pantau.settings')
    django.setup()
    
    print("=" * 60)
    print("BUGFIX-10 VERIFICATION")
    print("=" * 60)
    print()
    
    checks = [
        verify_bug_01_resolved_at_field(),
        verify_bug_02_project_field(),
        verify_project_assignments(),
    ]
    
    print()
    print("=" * 60)
    if all(checks):
        print("✓ ALL CHECKS PASSED - Ready for staging/production")
    else:
        print("✗ SOME CHECKS FAILED - Review before deployment")
    print("=" * 60)
