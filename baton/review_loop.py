"""Built-in focused review guidance and scoped schedule resolution."""

from pathlib import Path
from typing import Any

from .providers import effective_models, resolve_review_model, reviewer_providers, reviewer_selection, validate_review_models

DEFAULT_FOCUSED_REVIEWS = ("performance", "complexity", "security")
DEFAULT_GENERAL_ROUNDS = 3
REVIEW_LOOP_MODES = ("fixed", "adaptive")


def review_focus_catalog() -> dict[str, str]:
    catalog = {}
    for path in sorted(Path(__file__).with_name("review_focuses").glob("*.md")):
        text = path.read_text()
        if not text.strip():
            raise ValueError(f"Empty review focus guidance: {path.name}")
        catalog[path.stem] = text
    if not catalog or any(name not in catalog for name in DEFAULT_FOCUSED_REVIEWS):
        raise ValueError("Missing built-in review focus guidance")
    return catalog


def _scope(settings: Any, config: dict[str, Any], label: str, repair: str | None = None) -> dict[str, Any]:
    try:
        if not isinstance(settings, dict):
            raise ValueError("review_loop must be an object")
        unknown = settings.keys() - {"mode", "focused_reviews", "general_rounds", "focused_review_models"}
        if unknown:
            raise ValueError("Unknown review_loop settings: " + ", ".join(sorted(map(str, unknown))))
        if "mode" in settings and settings["mode"] not in REVIEW_LOOP_MODES:
            repair = repair or "baton config set --review-loop-mode fixed"
            raise ValueError("review_loop.mode must be fixed or adaptive")
        catalog = review_focus_catalog()
        if "focused_reviews" in settings:
            focuses = settings["focused_reviews"]
            if not isinstance(focuses, list) or any(not isinstance(name, str) or name not in catalog for name in focuses):
                raise ValueError("review_loop.focused_reviews must be a list of catalog names; valid names: " + ", ".join(catalog))
        if "general_rounds" in settings and (type(settings["general_rounds"]) is not int or settings["general_rounds"] < 0):
            raise ValueError("review_loop.general_rounds must be a nonnegative integer")
        models = settings.get("focused_review_models", {})
        if not isinstance(models, dict):
            raise ValueError("review_loop.focused_review_models must be an object")
        routes = reviewer_providers(config)
        for area, pairs in models.items():
            if area not in catalog:
                raise ValueError(f"Unknown review_loop.focused_review_models area {area!r}; valid names: {', '.join(catalog)}")
            validate_review_models(f"review_loop.focused_review_models.{area}", pairs, routes)
            for name, model in pairs.items():
                resolve_review_model(routes[name], reviewer_selection(config, name, model), config.get("model_tiers", {}))
        return settings
    except ValueError as error:
        if repair is None:
            repair = ("baton config set --review-focus performance --review-focus complexity --review-focus security; "
                      "for model errors use --remove-focused-review-model AREA.PROVIDER or --clear-focused-review-models")
        raise ValueError(f"{label}: {error}. Repair with {repair}") from error


def effective_review_loop(config: dict[str, Any], project: dict[str, Any] | None = None) -> dict[str, Any]:
    global_settings = _scope(config.get("review_loop", {}), config, "Global review_loop")
    local = {} if project is None else _scope(project.get("review_loop", {}), config,
                f"Project {project.get('name', '<project>')} review_loop",
                f"baton config set --selector {project.get('name', '<project>')} --inherit-review-loop")
    merged = {"mode": "fixed", "focused_reviews": list(DEFAULT_FOCUSED_REVIEWS),
              "general_rounds": DEFAULT_GENERAL_ROUNDS}
    for settings in (global_settings, local):
        for key in ("mode", "focused_reviews", "general_rounds"):
            if key in settings:
                merged[key] = list(settings[key]) if key == "focused_reviews" else settings[key]
    models: dict[str, dict[str, str]] = {}
    for settings in (global_settings, local):
        for area, pairs in settings.get("focused_review_models", {}).items():
            models.setdefault(area, {}).update(pairs)
    merged["focused_review_models"] = models
    return merged


def focused_review_selections(config: dict[str, Any], project: dict[str, Any] | None = None) -> dict[str, dict[str, str]]:
    """Each focus area's unresolved model selection per provider: a tier, a model ID or ``default``."""
    settings = effective_review_loop(config, project)
    normal = effective_models(config, "implementation_review_model")
    routes = reviewer_providers(config)
    result = {}
    for area in review_focus_catalog():
        selections = normal | settings["focused_review_models"].get(area, {})
        result[area] = {name: reviewer_selection(config, name, selections.get(name, "default")) for name in routes}
    return result


def resolved_focused_review_models(config: dict[str, Any], project: dict[str, Any] | None = None) -> dict[str, dict[str, str]]:
    routes = reviewer_providers(config)
    return {area: {provider: resolve_review_model(routes[provider], model, config.get("model_tiers", {}))
                   for provider, model in selections.items()}
            for area, selections in focused_review_selections(config, project).items()}


def review_project(selector: str | None = None) -> dict[str, Any] | None:
    from .manager import Manager
    from .errors import NoProject
    if selector is not None and not selector.strip():
        raise ValueError("--selector must name a project or coordinator slot")
    manager = Manager()
    if selector is None and not manager.initialized():
        return None
    manager.load()
    try:
        return manager.project(selector)
    except NoProject:
        if selector is not None:
            raise
        return None
