from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Lock
from urllib.request import ProxyHandler, Request, build_opener

from .gateway import GatewayFailure, available_route_catalog, stream_reply


_WARMUP_EXECUTOR = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="superharry-local-vision-warmup",
)
_WARMUP_KEYS = set()
_WARMUP_LOCK = Lock()


ROUTE_ALIASES = frozenset({"free", "auto", "superharry-free", "superharry-auto"})


def is_image_attachment(name="", media_type=""):
    name = name.lower() if isinstance(name, str) else ""
    media_type = media_type.lower() if isinstance(media_type, str) else ""
    return media_type.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg"))


def has_image_attachment(items):
    return any(
        is_image_attachment(
            getattr(item, "name", "") if not isinstance(item, dict) else item.get("name", ""),
            getattr(item, "media_type", "") if not isinstance(item, dict) else item.get("media_type", ""),
        )
        for item in items
    )


def is_vision_staff_authorized(user):
    if not user or not getattr(user, "is_active", False) or not getattr(user, "is_staff", False):
        return False
    if getattr(user, "is_superuser", False):
        return True
    return not user.groups.filter(name="Administrators").exists()


def _confirmed_image_support(route):
    if not isinstance(route, dict):
        return False
    capabilities = route.get("capabilities")
    capabilities = capabilities if isinstance(capabilities, dict) else {}
    true_keys = (
        "supportsVision", "supports_vision", "supportsVisionInput",
        "supports_vision_input", "supportsImage", "supportsImageInput",
        "supports_image", "supports_image_input", "image", "vision",
    )
    if any(capabilities.get(key) is True for key in true_keys):
        return True
    for key in ("input_modalities", "inputModalities", "modalities"):
        values = capabilities.get(key)
        if not isinstance(values, list):
            values = route.get(key)
        if isinstance(values, list) and any(
            isinstance(value, str) and value.lower() in ("image", "vision")
            for value in values
        ):
            return True
    if any(route.get(key) is True for key in true_keys):
        return True
    architecture = route.get("architecture")
    return isinstance(architecture, dict) and (
        architecture.get("modality") == "image"
        or isinstance(architecture.get("input_modalities"), list)
        and "image" in architecture["input_modalities"]
    )


def resolve_native_vision_route(selection, route_id, catalog):
    """Resolve native image input only for confirmed candidate routes."""
    if not isinstance(catalog, dict) or not isinstance(route_id, str) or not route_id:
        return None
    normalized_selection = selection.strip().lower() if isinstance(selection, str) else ""
    route_id = route_id.strip()
    normalized = route_id.lower()

    if normalized_selection in {"free", "explicit"} and normalized not in ROUTE_ALIASES:
        route = catalog.get(route_id)
        if not isinstance(route, dict) or not _confirmed_image_support(route):
            return None
        return route_id

    if normalized_selection == "auto" or normalized in ROUTE_ALIASES:
        alias = catalog.get(route_id)
        if not isinstance(alias, dict):
            alias = catalog.get(normalized)
        candidates = []
        if isinstance(alias, dict):
            for field in ("models", "targets", "routes", "autoTargets", "candidates"):
                values = alias.get(field)
                if isinstance(values, list):
                    candidates.extend(
                        item.get("model") if isinstance(item, dict) else item
                        for item in values
                        if (isinstance(item, str) and item)
                        or (isinstance(item, dict) and isinstance(item.get("model"), str))
                    )
        if not candidates:
            free_route = getattr(settings, "CHAT_MODEL", "")
            if free_route:
                candidates.append(free_route)
            candidates.extend(
                candidate_id
                for candidate_id in catalog
                if candidate_id != route_id
                and isinstance(candidate_id, str)
                and candidate_id.startswith("superharry-local/")
            )
        candidates = list(dict.fromkeys(candidate for candidate in candidates if isinstance(candidate, str)))
        if not candidates:
            return None
        if any(
            not isinstance(catalog.get(candidate), dict)
            or not _confirmed_image_support(catalog[candidate])
            for candidate in candidates
        ):
            return None
        return candidates[0]

    if normalized in ROUTE_ALIASES or "/" not in route_id:
        return None
    route = catalog.get(route_id)
    if not isinstance(route, dict) or not _confirmed_image_support(route):
        return None
    return route_id


def native_vision_supported(selection, route_id, catalog):
    return resolve_native_vision_route(selection, route_id, catalog) is not None


def resolve_local_vision_route(catalog):
    if not isinstance(catalog, dict):
        return None
    routes = [
        route_id
        for route_id, route in catalog.items()
        if isinstance(route_id, str)
        and route_id.startswith("superharry-vision/")
        and isinstance(route, dict)
        and not any(
            isinstance(route.get(field), list) and route.get(field)
            for field in ("models", "targets", "routes", "autoTargets", "candidates")
        )
    ]
    return sorted(routes)[0] if routes else None


def should_warm_local_vision(
    selection,
    route_id,
    catalog,
    policy,
    *,
    remote_vision_approval=False,
):
    """Whether saved image sources are eligible for local auxiliary warm-up."""
    if remote_vision_approval:
        return False
    if isinstance(policy, dict):
        automatic_preparation = policy.get("automatic_preparation")
    else:
        automatic_preparation = getattr(policy, "automatic_preparation", True)
    if automatic_preparation is False:
        return False
    return resolve_native_vision_route(selection, route_id, catalog) is None


def warm_local_vision(base_url=None, opener=None):
    base_url = base_url or getattr(
        settings,
        "LOCAL_VISION_URL",
        "http://host.docker.internal:18085",
    )
    client = opener or build_opener(ProxyHandler({}))
    request = Request(
        base_url.rstrip("/") + "/warm",
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with client.open(request, timeout=5) as response:
            payload = json.load(response)
        if payload.get("ready") is not True:
            return False
        return local_vision_health(base_url=base_url, opener=opener)
    except (OSError, json.JSONDecodeError):
        return False


def local_vision_health(base_url=None, opener=None):
    base_url = base_url or getattr(
        settings,
        "LOCAL_VISION_URL",
        "http://host.docker.internal:18085",
    )
    client = opener or build_opener(ProxyHandler({}))
    try:
        with client.open(base_url.rstrip("/") + "/health", timeout=5) as response:
            payload = json.load(response)
            return response.status == 200 and payload.get("backend") is True
    except (OSError, json.JSONDecodeError):
        return False


def cancel_local_vision_request(request_id, base_url=None, opener=None):
    if not isinstance(request_id, str) or not request_id:
        return False
    base_url = base_url or getattr(
        settings,
        "LOCAL_VISION_URL",
        "http://host.docker.internal:18085",
    )
    client = opener or build_opener(ProxyHandler({}))
    request = Request(
        base_url.rstrip("/") + "/cancel",
        data=json.dumps({"request_id": request_id}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with client.open(request, timeout=5) as response:
            payload = json.load(response)
            return payload.get("cancelled") is True
    except (OSError, json.JSONDecodeError):
        return False


def dispatch_local_vision_request(
    messages,
    *,
    request_id=None,
    catalog=None,
    opener=None,
):
    """Dispatch one auxiliary image request only to the concrete local vision route."""
    if not isinstance(messages, list) or not messages:
        raise GatewayFailure("A local vision request requires messages.")
    if catalog is None:
        try:
            catalog = available_route_catalog()
        except GatewayFailure:
            raise GatewayFailure("The local vision route catalog is unavailable.") from None
    route = resolve_local_vision_route(catalog)
    if route is None:
        raise GatewayFailure("The local vision destination is unavailable.")
    if not local_vision_health(opener=opener):
        if not warm_local_vision(opener=opener):
            raise GatewayFailure("The local vision runtime is unavailable.")
    text = []
    for event in stream_reply(
        messages,
        route_id=route,
        max_tokens=512,
        reasoning_effort="none",
        total_timeout=600,
        vision_request_id=request_id,
    ):
        if isinstance(event, str):
            text.append(event)
        elif isinstance(event, dict) and isinstance(event.get("text"), str):
            text.append(event["text"])
    return {
        "route": route,
        "text": "".join(text).strip(),
    }


def _warm_local_vision_rechecked(selection, route_id, policy, remote_vision_approval, source_key):
    try:
        catalog = available_route_catalog()
    except GatewayFailure:
        catalog = {}
    try:
        if should_warm_local_vision(
            selection,
            route_id,
            catalog,
            policy,
            remote_vision_approval=remote_vision_approval,
        ):
            warm_local_vision()
    finally:
        with _WARMUP_LOCK:
            _WARMUP_KEYS.discard(source_key)


def warm_local_vision_async(
    selection,
    route_id,
    catalog,
    policy,
    *,
    remote_vision_approval=False,
    source_key=None,
    executor=None,
):
    if not should_warm_local_vision(
        selection,
        route_id,
        catalog,
        policy,
        remote_vision_approval=remote_vision_approval,
    ):
        return False
    key = source_key or f"{selection}:{route_id}"
    with _WARMUP_LOCK:
        if key in _WARMUP_KEYS:
            return False
        _WARMUP_KEYS.add(key)
    runner = executor or _WARMUP_EXECUTOR
    runner.submit(
        _warm_local_vision_rechecked,
        selection,
        route_id,
        policy,
        remote_vision_approval,
        key,
    )
    return True


def validate_concrete_remote_destination(destination, catalog):
    if not isinstance(destination, str):
        return None
    destination = destination.strip()
    if not destination or destination.lower() in ROUTE_ALIASES or "/" not in destination:
        return None
    route = catalog.get(destination) if isinstance(catalog, dict) else None
    if not isinstance(route, dict) or not _confirmed_image_support(route):
        return None
    if any(
        isinstance(route.get(field), list) and route.get(field)
        for field in ("models", "targets", "routes", "autoTargets", "candidates")
    ):
        return None
    return destination


def recheck_remote_vision_dispatch(user, policy, catalog):
    if not is_vision_staff_authorized(user):
        return None
    if not policy or not policy.remote_opt_in:
        return None
    return validate_concrete_remote_destination(policy.remote_destination, catalog)


def resolve_chat_vision_dispatch(
    user,
    model_selection,
    route_id,
    catalog,
    has_image,
    *,
    vision_request=False,
    remote_vision_approval=False,
):
    if not has_image:
        return route_id
    selected_route_id = route_id
    if model_selection == "free":
        selected_route_id = getattr(settings, "CHAT_MODEL", "")
    elif model_selection == "auto":
        from .models import ChatRoute
        selected_route_id = ChatRoute.active_id()
    elif isinstance(model_selection, str) and model_selection not in ROUTE_ALIASES:
        selected_route_id = model_selection
    native_route = resolve_native_vision_route(model_selection, selected_route_id, catalog)
    if remote_vision_approval:
        from .models import VisionPolicy

        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        remote_route = recheck_remote_vision_dispatch(user, policy, catalog)
        if remote_route is not None:
            if native_route is not None:
                return None
            return remote_route
        return None
    if native_route is not None:
        return native_route
    if vision_request:
        return resolve_local_vision_route(catalog)
    return route_id


@login_required
@require_http_methods(("GET", "POST"))
def vision_policy_api(request):
    from .models import VisionPolicy

    if not is_vision_staff_authorized(request.user):
        return JsonResponse({"error": "Staff authorization is required."}, status=403)

    policy = VisionPolicy.objects.get_or_create(pk=1)[0]
    if request.method == "GET":
        return JsonResponse({"policy": policy.as_dict()})

    def positive_bounded(name, minimum, maximum):
        raw = request.POST.get(name)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError("Enter valid positive bounded limits.")
        if str(value) != str(raw).strip() or not minimum <= value <= maximum:
            raise ValueError("Enter valid positive bounded limits.")
        return value

    try:
        auxiliary_model = request.POST.get("auxiliary_model", "").strip()
        if len(auxiliary_model) > 255 or not auxiliary_model:
            raise ValueError("Enter a valid local auxiliary model.")
        ocr_engine = request.POST.get("ocr_engine", "")
        ocr_device = request.POST.get("ocr_device", "")
        placement = request.POST.get("placement", "")
        if ocr_engine != "paddleocr":
            raise ValueError("Select CPU PaddleOCR.")
        if ocr_device != "cpu":
            raise ValueError("Select CPU placement.")
        if placement != "adaptive":
            raise ValueError("Select adaptive placement.")
        automatic_preparation = request.POST.get("automatic_preparation") in ("1", "true", "yes", "on")
        max_active_inspections = positive_bounded("max_active_inspections", 1, 16)
        idle_seconds = positive_bounded("idle_seconds", 1, 86400)
        remote_opt_in = request.POST.get("remote_opt_in") in ("1", "true", "yes", "on")
        remote_destination = request.POST.get("remote_destination", "").strip()
        if remote_opt_in:
            try:
                catalog = available_route_catalog()
            except GatewayFailure as failure:
                raise ValueError(str(failure)) from None
            remote_destination = validate_concrete_remote_destination(remote_destination, catalog)
            if remote_destination is None:
                raise ValueError("Select a concrete OmniRoute vision destination. Routing aliases are not allowed.")
        elif remote_destination:
            remote_destination = ""
    except ValueError as failure:
        return JsonResponse({"error": str(failure)}, status=400)

    policy.auxiliary_model = auxiliary_model
    policy.ocr_engine = ocr_engine
    policy.ocr_device = ocr_device
    policy.placement = placement
    policy.automatic_preparation = automatic_preparation
    policy.max_active_inspections = max_active_inspections
    policy.idle_seconds = idle_seconds
    policy.remote_opt_in = remote_opt_in
    policy.remote_destination = remote_destination
    policy.save()
    from .local_router import export_vision_policy
    try:
        export_vision_policy(policy)
    except OSError:
        pass
    return JsonResponse({"policy": policy.as_dict(), "message": "Vision policy updated."})
