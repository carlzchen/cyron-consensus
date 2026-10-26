"""brief Celery tasks (names per contracts/tasks.yaml)."""

from consensus.brief import service
from consensus.core.celery_app import celery_app


@celery_app.task(name="consensus.brief.generate_all")
def generate_all() -> int:
    """Morning sweep: expire/fail stale briefs, then start one brief per active user with a watchlist."""
    return service.generate_all()


@celery_app.task(name="consensus.brief.generate_for_user")
def generate_for_user(brief_id: int) -> int | None:
    """Run the LangGraph flow for one brief until the review interrupt."""
    return service.run_generation(brief_id)
