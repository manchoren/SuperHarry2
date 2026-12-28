from pathlib import Path
from io import BytesIO

from django import forms
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from PIL import Image, ImageOps, UnidentifiedImageError
from django.utils.translation import gettext, gettext_lazy, ngettext

from .gateway import GatewayFailure, available_route_catalog
from .models import ChatLimits, Conversation, ModelFavorite, ModelVisibility, TelegramLinkChallenge, UserProfile, VisionPolicy
from .languages import SUPPORTED_INTERFACE_LANGUAGES
from .telegram import active_telegram_link, create_telegram_challenge, revoke_telegram_link
from .conversation_workspaces import close_workspace_admission
from .vision import is_vision_staff_authorized


class ProfileForm(forms.ModelForm):
    class Meta:
        model = get_user_model()
        fields = ("first_name", "last_name", "email")
        labels = {
            "first_name": gettext_lazy("First name"),
            "last_name": gettext_lazy("Last name"),
            "email": gettext_lazy("Email"),
        }


class InterfaceLanguageForm(forms.Form):
    interface_language = forms.ChoiceField(
        choices=(("en", "English"), ("es-419", "Español (Latinoamérica)")),
        label=gettext_lazy("Interface language"),
    )


class WorkspaceQuotaForm(forms.ModelForm):
    class Meta:
        model = ChatLimits
        fields = (
            "workspace_conversation_bytes",
            "workspace_conversation_files",
            "workspace_account_bytes",
            "workspace_account_files",
        )
        labels = {
            "workspace_conversation_bytes": gettext_lazy("Conversation byte limit"),
            "workspace_conversation_files": gettext_lazy("Conversation file limit"),
            "workspace_account_bytes": gettext_lazy("Account byte limit"),
            "workspace_account_files": gettext_lazy("Account file limit"),
        }


def guidance():
    return (Path(__file__).resolve().parent.parent / "SOUL.md").read_text(encoding="utf-8")


def can_manage_models(user):
    return user.is_superuser or (
        user.is_active
        and user.groups.filter(name="Administrators").exists()
    )


def handle_telegram_conversation_action(request, telegram_link, action):
    if telegram_link is None:
        return None, gettext("Link a Telegram chat first.")
    if action == "telegram-conversation-create":
        model = request.POST.get("model", "")
        if not model:
            model = (
                telegram_link.active_conversation.preferred_model
                if telegram_link.active_conversation_id
                else telegram_link.saved_model
            )
        try:
            route_catalog = available_route_catalog()
        except GatewayFailure:
            return telegram_link, gettext("The model catalog is unavailable.")
        if len(model) > 255 or not telegram_selection_is_enabled(model, route_catalog):
            raise ValueError(gettext("Select a configured model."))
        conversation = Conversation.objects.create(
            owner=request.user,
            title=gettext("Telegram conversation"),
            memory_enabled=telegram_link.saved_memory_enabled,
            preferred_model=model,
            telegram_managed=True,
        )
        telegram_link.active_conversation = conversation
        telegram_link.saved_model = model
        telegram_link.saved_memory_enabled = conversation.memory_enabled
        telegram_link.save(update_fields=("active_conversation", "saved_model", "saved_memory_enabled"))
        return telegram_link, gettext("Telegram conversation created.")

    if action == "telegram-conversation-model":
        conversation_id = request.POST.get("conversation_id")
        if str(conversation_id) != str(telegram_link.active_conversation_id):
            raise ValueError(gettext("Select the active Telegram conversation to change its model."))
        conversation = Conversation.objects.filter(
            owner=request.user,
            pk=conversation_id,
        ).first()
        if conversation is None:
            raise ValueError(gettext("Conversation not found."))
        model = request.POST.get("model", "auto")
        try:
            route_catalog = available_route_catalog()
        except GatewayFailure:
            raise
        if len(model) > 255 or not telegram_selection_is_enabled(
            model,
            route_catalog,
            conversation.preferred_model,
        ):
            raise ValueError(gettext("Select a configured model."))
        conversation.preferred_model = model
        conversation.telegram_managed = True
        conversation.save(update_fields=("preferred_model", "telegram_managed"))
        telegram_link.saved_model = model
        telegram_link.save(update_fields=("saved_model",))
        return telegram_link, gettext("Telegram conversation model updated.")

    conversation = Conversation.objects.filter(
        owner=request.user,
        pk=request.POST.get("conversation_id"),
    ).filter(Q(telegram_managed=True) | Q(pk=telegram_link.active_conversation_id)).first()
    if conversation is None:
        return telegram_link, gettext("Conversation not found.")
    if action == "telegram-conversation-switch":
        telegram_link.active_conversation = conversation
        conversation.telegram_managed = True
        conversation.save(update_fields=("telegram_managed",))
        telegram_link.saved_model = conversation.preferred_model
        telegram_link.saved_memory_enabled = conversation.memory_enabled
        telegram_link.save(update_fields=("active_conversation", "saved_model", "saved_memory_enabled"))
        return telegram_link, gettext("Telegram conversation switched.")
    if action == "telegram-conversation-delete":
        if request.POST.get("confirmation") != "DELETE":
            raise ValueError(gettext("Confirm the conversation deletion by selecting the confirmation checkbox."))
        if telegram_link.active_conversation_id == conversation.pk:
            telegram_link.saved_model = conversation.preferred_model
            telegram_link.saved_memory_enabled = conversation.memory_enabled
            telegram_link.active_conversation = None
            telegram_link.save(update_fields=("active_conversation", "saved_model", "saved_memory_enabled"))
        close_workspace_admission(request.user, conversation)
        conversation.delete()
        return telegram_link, gettext("Telegram conversation deleted.")
    return telegram_link, gettext("Conversation not found.")


def telegram_selection_is_enabled(selection, route_catalog, current_selection=None):
    routes = set(route_catalog)
    if selection == "free":
        route_id = django_settings.CHAT_MODEL
    elif selection == "auto":
        from .models import ChatRoute
        route_id = ChatRoute.active_id()
    else:
        route_id = selection
    if route_id not in routes:
        return False
    if selection == current_selection:
        return True
    return ModelVisibility.is_enabled(route_id)


@login_required
@require_http_methods(["GET", "POST"])
def settings(request):
    profile_error = ""
    profile_notice = ""
    password_notice = ""
    active_settings_section = request.session.pop("active_settings_section", "profile")
    telegram_notice = ""
    profile_form = ProfileForm(
        request.POST if request.method == "POST" and request.POST.get("action") == "profile" else None,
        instance=request.user,
    )
    profile_language = (
        UserProfile.objects.filter(user=request.user)
        .values_list("interface_language", flat=True)
        .first()
        or "en"
    )
    interface_language_form = (
        InterfaceLanguageForm(
            request.POST,
            initial={"interface_language": profile_language},
        )
        if request.method == "POST"
        and request.POST.get("action") == "profile"
        and "interface_language" in request.POST
        else InterfaceLanguageForm(initial={"interface_language": profile_language})
    )
    password_form = PasswordChangeForm(request.user, request.POST if request.method == "POST" and request.POST.get("action") == "password" else None)
    has_avatar = bool(UserProfile.objects.filter(user=request.user).exclude(avatar__isnull=True).exclude(avatar=b"").exists())
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "profile":
            active_settings_section = "profile"
            language_submitted = "interface_language" in request.POST
            language_valid = (
                interface_language_form.is_valid() if language_submitted else True
            )
            if profile_form.is_valid() and language_valid:
                with transaction.atomic():
                    profile_form.save()
                    if language_submitted:
                        UserProfile.objects.update_or_create(
                            user=request.user,
                            defaults={
                                "interface_language": interface_language_form.cleaned_data[
                                    "interface_language"
                                ],
                            },
                        )
                profile_notice = gettext("Profile updated.")
                profile_form = ProfileForm(instance=request.user)
                interface_language_form = InterfaceLanguageForm(
                    {
                        "interface_language": (
                            UserProfile.objects.filter(user=request.user)
                            .values_list("interface_language", flat=True)
                            .first()
                            or "en"
                        ),
                    }
                )
        elif action == "password":
            active_settings_section = "profile"
            if password_form.is_valid():
                user = password_form.save()
                update_session_auth_hash(request, user)
                password_notice = gettext("Password updated.")
                password_form = PasswordChangeForm(user)
        elif action == "remove-avatar":
            UserProfile.objects.filter(user=request.user).update(avatar=None)
            has_avatar = False
            profile_notice = gettext("Profile image removed.")
        elif action == "avatar":
            upload = request.FILES.get("avatar")
            if not upload or upload.size > django_settings.AVATAR_MAX_BYTES:
                profile_error = gettext("Choose a PNG or JPEG within the profile image size limit.")
            else:
                try:
                    with Image.open(upload) as image:
                        if image.format not in ("PNG", "JPEG") or image.width * image.height > 20_000_000:
                            raise ValueError
                        image = ImageOps.exif_transpose(image)
                        image.thumbnail((256, 256))
                        image = image.convert("RGBA")
                        output = BytesIO()
                        image.save(output, format="PNG")
                    UserProfile.objects.update_or_create(user=request.user, defaults={"avatar": output.getvalue()})
                    has_avatar = True
                    profile_notice = gettext("Profile image updated.")
                except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
                    profile_error = gettext("Choose a valid PNG or JPEG image.")
        elif action == "telegram-link":
            active_settings_section = "telegram"
            telegram_challenge = create_telegram_challenge(request.user)
            telegram_notice = gettext("Telegram linking challenge created.")
        elif action == "telegram-revoke":
            active_settings_section = "telegram"
            revoke_telegram_link(request.user)
            telegram_link = None
            telegram_notice = gettext("Telegram chat revoked.")
        elif action in {"telegram-conversation-create", "telegram-conversation-switch", "telegram-conversation-delete", "telegram-conversation-model"}:
            active_settings_section = "telegram"
            telegram_link = active_telegram_link(request.user)
            try:
                telegram_link, telegram_notice = handle_telegram_conversation_action(
                    request,
                    telegram_link,
                    action,
                )
            except GatewayFailure:
                return HttpResponse(gettext("The model catalog is unavailable."), status=503)
            except ValueError as failure:
                return HttpResponse(str(failure), status=400)
        else:
            return HttpResponse(status=400)
    manage_models = can_manage_models(request.user)
    vision_staff = is_vision_staff_authorized(request.user)
    telegram_link = active_telegram_link(request.user)
    telegram_conversations = (
        Conversation.objects.filter(owner=request.user).filter(
            Q(telegram_managed=True)
            | Q(pk=telegram_link.active_conversation_id)
        ).order_by("-last_opened_at", "-pk")
        if telegram_link is not None else Conversation.objects.none()
    )
    telegram_active_conversation_id = (
        telegram_link.active_conversation_id if telegram_link is not None else None
    )
    telegram_model_options = []
    telegram_model_selection = "auto"
    if telegram_link is not None:
        from .models import ChatRoute
        active_conversation = telegram_link.active_conversation
        telegram_model_selection = (
            active_conversation.preferred_model
            if active_conversation is not None
            else telegram_link.saved_model
        )
        try:
            telegram_catalog = available_route_catalog()
        except GatewayFailure:
            telegram_catalog = {}
        telegram_model_options = [
            {"id": "auto", "label": gettext("Auto")},
            {"id": "free", "label": gettext("Free")},
        ]
        telegram_model_options.extend(
            {"id": route, "label": route}
            for route in sorted(telegram_catalog)
            if ModelVisibility.is_enabled(route) or route == telegram_model_selection
        )
        if telegram_model_selection not in {"auto", "free"} and telegram_model_selection not in telegram_catalog:
            telegram_model_options.append({
                "id": telegram_model_selection,
                "label": f"{telegram_model_selection} (unavailable)",
            })
    telegram_challenge = None
    challenge_token = request.session.pop("telegram_challenge_token", None)
    if challenge_token:
        telegram_challenge = TelegramLinkChallenge.objects.filter(
            token=challenge_token,
            account=request.user,
            consumed_at__isnull=True,
            revoked_at__isnull=True,
        ).first()
    workspace_quota_form = WorkspaceQuotaForm(
        instance=ChatLimits.objects.get(pk=1),
    )
    vision_policy = VisionPolicy.objects.get_or_create(pk=1)[0] if vision_staff else None
    model_rows = []
    model_error = ""
    if manage_models:
        try:
            catalog = available_route_catalog()
        except GatewayFailure as failure:
            model_error = str(failure)
        else:
            model_ids = sorted(catalog)
            with transaction.atomic():
                ModelVisibility.objects.bulk_create(
                    [
                        ModelVisibility(model_id=model_id)
                        for model_id in model_ids
                    ],
                    ignore_conflicts=True,
                )
            visibility = {
                row.model_id: row.enabled
                for row in ModelVisibility.objects.filter(model_id__in=model_ids)
            }
            favorites = set(
                ModelFavorite.objects.filter(
                    user=request.user,
                    model_id__in=model_ids,
                ).values_list("model_id", flat=True)
            )
            model_rows = [
                {
                    "id": model_id,
                    "label": catalog[model_id].get("name") or model_id,
                    "enabled": visibility.get(model_id, True),
                    "favorite": model_id in favorites,
                }
                for model_id in model_ids
            ]
    return render(request, "account_settings.html", {
        "soul": guidance(),
        "avatar_guidance": gettext("Choose a PNG or JPEG image. Maximum file size: %(size)s.") % {
            "size": f"{django_settings.AVATAR_MAX_BYTES / (1024 * 1024):.1f} MB",
        },
        "profile_form": profile_form,
        "interface_language_form": interface_language_form,
        "password_form": password_form,
        "profile_error": profile_error,
        "profile_notice": profile_notice,
        "password_notice": password_notice,
        "active_settings_section": active_settings_section,
        "has_avatar": has_avatar,
        "avatar_max_bytes": django_settings.AVATAR_MAX_BYTES,
        "avatar_max_mb": django_settings.AVATAR_MAX_BYTES / (1024 * 1024),
        "avatar_initial": request.user.first_name or request.user.username,
        "can_manage_models": manage_models,
        "can_manage_vision": vision_staff,
        "workspace_quota_form": workspace_quota_form,
        "vision_policy": vision_policy,
        "model_rows": model_rows,
        "model_error": model_error,
        "telegram_link": telegram_link,
        "telegram_challenge": telegram_challenge,
        "telegram_notice": telegram_notice,
        "telegram_conversations": telegram_conversations,
        "telegram_active_conversation_id": telegram_active_conversation_id,
        "telegram_model_options": telegram_model_options,
        "telegram_model_selection": telegram_model_selection,
        "TELEGRAM_BOT_USERNAME": django_settings.TELEGRAM_BOT_USERNAME,
    })


@login_required
@require_POST
def update_workspace_quota(request):
    if not can_manage_models(request.user):
        return JsonResponse({"error": gettext("Administrator access is required.")}, status=403)
    with transaction.atomic():
        limits = ChatLimits.objects.select_for_update().get(pk=1)
        form = WorkspaceQuotaForm(request.POST, instance=limits)
        if not form.is_valid():
            errors = {
                field: messages[0]
                for field, messages in form.errors.get_json_data().items()
            }
            return JsonResponse({"error": gettext("Enter valid positive workspace limits."), "fields": errors}, status=400)
        form.save()
    return JsonResponse({
        "message": gettext("Workspace limits updated."),
        "workspace_conversation_bytes": limits.workspace_conversation_bytes,
        "workspace_conversation_files": limits.workspace_conversation_files,
        "workspace_account_bytes": limits.workspace_account_bytes,
        "workspace_account_files": limits.workspace_account_files,
    })


@login_required
@require_POST
def update_model_setting(request):
    if not can_manage_models(request.user):
        return JsonResponse({"error": gettext("Administrator access is required.")}, status=403)
    try:
        routes = set(available_route_catalog())
    except GatewayFailure as failure:
        return JsonResponse({"error": str(failure)}, status=503)
    action = request.POST.get("action", "")
    if action == "bulk_availability":
        enabled_value = request.POST.get("enabled")
        if enabled_value not in ("0", "1"):
            return JsonResponse({"error": gettext("Choose Available or Disabled.")}, status=400)
        model_ids = list(dict.fromkeys(request.POST.getlist("models")))
        if not model_ids:
            return JsonResponse({"error": gettext("Select at least one model.")}, status=400)
        if any(not 0 < len(model_id) <= 255 for model_id in model_ids):
            return JsonResponse({"error": gettext("Select valid model IDs.")}, status=400)
        if any(model_id not in routes for model_id in model_ids):
            return JsonResponse(
                {
                    "error": gettext("A selected model is no longer in the gateway catalog. Refresh the list and try again."),
                },
                status=409,
            )
        enabled = enabled_value == "1"
        changed = 0
        favorites_removed = 0
        with transaction.atomic():
            visibility = {
                row.model_id: row.enabled
                for row in ModelVisibility.objects.select_for_update().filter(
                    model_id__in=model_ids
                )
            }
            changed_ids = [
                model_id
                for model_id in model_ids
                if visibility.get(model_id, True) != enabled
            ]
            for model_id in changed_ids:
                ModelVisibility.objects.update_or_create(
                    model_id=model_id,
                    defaults={"enabled": enabled},
                )
            if not enabled and changed_ids:
                favorites_removed, _ = ModelFavorite.objects.filter(
                    model_id__in=changed_ids
                ).delete()
            changed = len(changed_ids)
        if enabled:
            message = (
                gettext("Enabled %(count)d model.") % {"count": changed}
                if changed == 1
                else gettext("Enabled %(count)d models.") % {"count": changed}
            )
        else:
            model_message = (
                gettext("Disabled %(count)d model.") % {"count": changed}
                if changed == 1
                else gettext("Disabled %(count)d models.") % {"count": changed}
            )
            favorite_message = (
                gettext("Removed %(count)d favorite.") % {"count": favorites_removed}
                if favorites_removed == 1
                else gettext("Removed %(count)d favorites.") % {"count": favorites_removed}
            )
            message = f"{model_message} {favorite_message}"
        return JsonResponse({
            "changed": changed,
            "favorites_removed": favorites_removed,
            "enabled": enabled,
            "message": message,
        })
    model_id = request.POST.get("model", "")
    if not 0 < len(model_id) <= 255 or model_id not in routes:
        return JsonResponse(
            {"error": gettext("Select a model reported by the gateway.")},
            status=400,
        )
    action = request.POST.get("action", "")
    if action == "availability":
        enabled_value = request.POST.get("enabled")
        if enabled_value not in ("0", "1"):
            return JsonResponse({"error": gettext("Choose Available or Disabled.")}, status=400)
        enabled = enabled_value == "1"
        favorites_removed = 0
        with transaction.atomic():
            ModelVisibility.objects.update_or_create(
                model_id=model_id,
                defaults={"enabled": enabled},
            )
            if not enabled:
                favorites_removed, _ = ModelFavorite.objects.filter(
                    model_id=model_id
                ).delete()
        message = (
            gettext("Model available. %(model_id)s can be selected in chat.") % {"model_id": model_id}
            if enabled
            else ngettext(
                "Model disabled. Removed %(count)d favorite.",
                "Model disabled. Removed %(count)d favorites.",
                favorites_removed,
            ) % {"count": favorites_removed}
        )
        return JsonResponse({
            "model": model_id,
            "enabled": enabled,
            "favorites_removed": favorites_removed,
            "message": message,
        })
    if action == "favorite":
        if not ModelVisibility.is_enabled(model_id):
            return JsonResponse(
                {"error": gettext("Enable the model before adding it to favorites.")},
                status=409,
            )
        favorite_value = request.POST.get("favorite")
        if favorite_value not in ("0", "1"):
            return JsonResponse(
                {"error": gettext("Choose whether to favorite this model.")},
                status=400,
            )
        favorite = favorite_value == "1"
        if favorite:
            ModelFavorite.objects.get_or_create(
                user=request.user,
                model_id=model_id,
            )
            message = gettext("%(model_id)s added to favorites.") % {"model_id": model_id}
        else:
            ModelFavorite.objects.filter(
                user=request.user,
                model_id=model_id,
            ).delete()
            message = gettext("%(model_id)s removed from favorites.") % {"model_id": model_id}
        return JsonResponse({
            "model": model_id,
            "favorite": favorite,
            "message": message,
        })
    return JsonResponse({"error": gettext("Choose a supported model update.")}, status=400)


@login_required
@require_GET
def avatar(request):
    data = UserProfile.objects.filter(user=request.user).values_list("avatar", flat=True).first()
    if not data:
        return HttpResponse(status=404)
    return HttpResponse(bytes(data), content_type="image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
