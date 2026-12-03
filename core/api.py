# core/api.py — shared API building blocks. Everything here keeps one company's data away from another's.
from rest_framework import mixins, serializers, viewsets


class CompanyPK(serializers.PrimaryKeyRelatedField):
    """A link to another record (customer, product, driver …) that must belong to the signed-in user's company.
    An id from another company is answered exactly like an id that does not exist."""

    def __init__(self, model, company_path='company', **kwargs):
        self.model = model
        self.company_path = company_path
        super().__init__(**kwargs)

    def get_queryset(self):
        request = self.context['request']
        return self.model.objects.filter(**{self.company_path: request.tenant})


class CompanyViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.CreateModelMixin,
                     mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """List, view, add and change — never delete (records are switched off instead, so history stays whole)."""
    http_method_names = ['get', 'post', 'patch', 'head', 'options']

    def get_queryset(self):
        return super().get_queryset().filter(company=self.request.tenant)

    def perform_create(self, serializer):
        serializer.save(company=self.request.tenant)


def flag(request, name):
    return str(request.query_params.get(name, '')).lower() in ('1', 'true', 'yes')


def clean_text(value):
    """Trim and collapse runs of spaces in one-line text typed on a tablet."""
    return ' '.join(str(value or '').split())
