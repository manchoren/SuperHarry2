from django.utils.translation import activate
from django.contrib.auth.views import LoginView
from django.contrib.auth.views import LogoutView
from django.http import JsonResponse
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from .models import UserProfile

SUPPORTED_INTERFACE_LANGUAGES = ("en", "es-419")
DEFAULT_INTERFACE_LANGUAGE = "en"
INTERFACE_LANGUAGE_SESSION_KEY = "interface_language"


def is_supported_interface_language(language):
    return language in SUPPORTED_INTERFACE_LANGUAGES


def profile_interface_language(user):
    if not user.is_authenticated:
        return DEFAULT_INTERFACE_LANGUAGE
    return (
        UserProfile.objects.filter(user=user)
        .values_list("interface_language", flat=True)
        .first()
        or DEFAULT_INTERFACE_LANGUAGE
    )


def temporary_interface_language(request):
    language = request.session.get(INTERFACE_LANGUAGE_SESSION_KEY)
    return language if is_supported_interface_language(language) else DEFAULT_INTERFACE_LANGUAGE


def activate_interface_language(language):
    if not is_supported_interface_language(language):
        language = DEFAULT_INTERFACE_LANGUAGE
    activate(language)
    return language


@require_POST
def set_interface_language(request):
    language = request.POST.get("language")
    if not is_supported_interface_language(language):
        return JsonResponse({"error": gettext("Unsupported interface language.")}, status=400)
    active_response = request.POST.get("active_response") == "true"
    language = activate_interface_language(language)
    if request.user.is_authenticated:
        profile, _ = UserProfile.objects.get_or_create(user=request.user)
        if profile.interface_language != language:
            profile.interface_language = language
            profile.save(update_fields=("interface_language",))
    request.session[INTERFACE_LANGUAGE_SESSION_KEY] = language
    return JsonResponse({
        "language": language,
        "active_response": active_response,
    })


class InterfaceLoginView(LoginView):
    def dispatch(self, request, *args, **kwargs):
        if request.method == "POST":
            language = request.POST.get("interface_language")
            if language is not None:
                if not is_supported_interface_language(language):
                    return JsonResponse({"error": gettext("Unsupported interface language.")}, status=400)
                language = activate_interface_language(language)
                request.session[INTERFACE_LANGUAGE_SESSION_KEY] = language
                request.interface_language = language
        return super().dispatch(request, *args, **kwargs)

    def form_invalid(self, form):
        form._errors.pop("__all__", None)
        form.add_error(
            None,
            gettext(
                "Please enter a correct username and password."
            ),
        )
        self.request.interface_language = getattr(
            self.request,
            "interface_language",
            DEFAULT_INTERFACE_LANGUAGE,
        )
        return super().form_invalid(form)

    def form_valid(self, form):
        response = super().form_valid(form)
        language = profile_interface_language(self.request.user)
        self.request.session[INTERFACE_LANGUAGE_SESSION_KEY] = language
        activate_interface_language(language)
        self.request.interface_language = language
        return response


class InterfaceLogoutView(LogoutView):
    def dispatch(self, request, *args, **kwargs):
        request.session[INTERFACE_LANGUAGE_SESSION_KEY] = DEFAULT_INTERFACE_LANGUAGE
        return super().dispatch(request, *args, **kwargs)
