from __future__ import annotations

from app.models.contracts import DemoItem

_DEMO_CATALOG: tuple[tuple[DemoItem, str], ...] = (
    (
        DemoItem(
            demo_id="for_bigger_fun",
            title="For Bigger Fun",
            archetype="Mixed Broadcast / Comedy",
            duration_sec=60.0,
            est_seconds=120.0,
            thumbnail_url=None,
        ),
        "sample/ForBiggerFun.mp4",
    ),
    (
        DemoItem(
            demo_id="for_bigger_escapes",
            title="For Bigger Escapes",
            archetype="Action / Commercial",
            duration_sec=15.0,
            est_seconds=35.0,
            thumbnail_url=None,
        ),
        "sample/ForBiggerEscapes.mp4",
    ),
    (
        DemoItem(
            demo_id="google_work_short",
            title="Google Work Short",
            archetype="Speaker / Interview",
            duration_sec=14.0,
            est_seconds=30.0,
            thumbnail_url=None,
        ),
        "sample/googlework_short.mp4",
    ),
)

_DEMO_BY_ID: dict[str, tuple[DemoItem, str]] = {
    item.demo_id: (item, gcs_path) for item, gcs_path in _DEMO_CATALOG
}


def list_demos() -> list[DemoItem]:
    """Return the server-allowlisted demo clips catalog (zero raw gs:// URIs)."""
    return [item for item, _ in _DEMO_CATALOG]


def resolve_demo(demo_id: str) -> tuple[DemoItem, str] | None:
    """Resolve an allowlisted demo_id to (DemoItem, relative_gcs_object_path)."""
    return _DEMO_BY_ID.get(demo_id)
