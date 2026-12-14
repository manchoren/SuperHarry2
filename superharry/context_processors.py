from .models import CsvFile
from .languages import DEFAULT_INTERFACE_LANGUAGE


def interface_language(request):
    language = getattr(request, "interface_language", DEFAULT_INTERFACE_LANGUAGE)
    return {
        "interface_language": language,
        "interface_language_label": "Español (Latinoamérica)" if language == "es-419" else "English",
    }


def navigation(request):
    if not request.user.is_authenticated:
        return {}
    return {
        "can_manage_accounts": request.user.is_superuser
        or (
            request.user.is_staff
            and request.user.groups.filter(name="Administrators").exists()
        ),
        "has_previous_csv_results": CsvFile.objects.filter(
            owner=request.user, summary__isnull=False
        ).exists()
    }
