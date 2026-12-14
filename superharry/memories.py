import re
from django.utils.translation import gettext

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models.functions import Substr
from django.http import Http404, HttpResponseRedirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from .models import SavedMemory


def relevant_memory_excerpts(owner_id, prompt):
    terms = set(re.findall(r"\b[^\W\d_]{3,}\b", prompt[:4000].casefold()))
    if not terms:
        return []
    candidates = SavedMemory.objects.filter(owner_id=owner_id).values_list(
        Substr("content", 1, 1000), flat=True
    )[:100]
    scored = []
    for excerpt in candidates:
        words = set(re.findall(r"\b[^\W\d_]{3,}\b", excerpt.casefold()))
        if matches := len(terms & words):
            scored.append((matches, excerpt))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [excerpt for _, excerpt in scored[:3]]


@method_decorator(never_cache, name="dispatch")
class OwnedMemoryView(LoginRequiredMixin):
    model = SavedMemory
    success_url = reverse_lazy("memories")

    def get_queryset(self):
        return super().get_queryset().filter(owner=self.request.user)


class MemoryList(OwnedMemoryView, ListView):
    template_name = "memories/list.html"
    context_object_name = "memories"


class MemoryDetail(OwnedMemoryView, DetailView):
    template_name = "memories/detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({
            "back_url": reverse("memories"),
            "breadcrumbs": [{"label": gettext("Saved memories"), "url": reverse("memories")},
                            {"label": gettext("Memory details"), "url": ""}],
        })
        return context


class MemoryCreate(OwnedMemoryView, CreateView):
    fields = ("content",)
    template_name = "memories/form.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({"back_url": reverse("memories"), "breadcrumbs": [{"label": gettext("Saved memories"), "url": reverse("memories")}, {"label": gettext("Add memory"), "url": ""}]})
        return context

    def form_valid(self, form):
        form.instance.owner = self.request.user
        return super().form_valid(form)


class MemoryEdit(OwnedMemoryView, UpdateView):
    fields = ("content",)
    template_name = "memories/form.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({"back_url": reverse("memory-detail", args=(self.object.pk,)), "breadcrumbs": [{"label": gettext("Saved memories"), "url": reverse("memories")}, {"label": gettext("Memory details"), "url": reverse("memory-detail", args=(self.object.pk,))}, {"label": gettext("Edit"), "url": ""}]})
        return context

    def form_valid(self, form):
        updated = self.get_queryset().filter(pk=self.object.pk).update(
            content=form.cleaned_data["content"]
        )
        if not updated:
            raise Http404
        return HttpResponseRedirect(self.get_success_url())


class MemoryDelete(OwnedMemoryView, DeleteView):
    http_method_names = ("get", "head", "post", "options")
    template_name = "memories/delete.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        detail_url = reverse("memory-detail", args=(self.object.pk,))
        context.update({"back_url": detail_url, "breadcrumbs": [{"label": gettext("Saved memories"), "url": reverse("memories")}, {"label": gettext("Memory details"), "url": detail_url}, {"label": gettext("Delete"), "url": ""}]})
        return context
