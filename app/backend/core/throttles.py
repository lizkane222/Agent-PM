from rest_framework.throttling import AnonRateThrottle


class WebhookRateThrottle(AnonRateThrottle):
    """Per-IP bucket for provider callbacks (Twilio, Slack, Google push), separate from "anon"
    so legitimate bursts are not dropped. Signature/secret checks still run on every request."""
    scope = "webhook"
