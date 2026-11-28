"""DowntimeMAR Guard: fail-closed reconciliation of paper MAR entries after an EHR outage.

Research prototype. All clinical intervals and high-alert rules are
``pending_physician_signoff`` and must not be used for patient care.
"""

__version__ = "0.1.0"
SIGN_OFF_STATUS = "pending_physician_signoff"
