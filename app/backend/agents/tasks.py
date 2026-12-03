"""Celery tasks for the agents app."""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="agents.purge_private_results")
def purge_private_results() -> int:
    """Delete private results past their expiry (customer data is kept only as long as it is useful)."""
    from . import private_results

    deleted = private_results.purge_expired()
    logger.info("Purged %d expired private result(s)", deleted)
    return deleted
