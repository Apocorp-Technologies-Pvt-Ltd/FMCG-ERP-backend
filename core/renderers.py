# core/renderers.py — every amount leaves the server as exact text ("1250.50"), never as a rounded float, whether
# it comes from a serializer or from a hand-built answer (home screen, reports, trip sheet).
from decimal import Decimal

from rest_framework.renderers import JSONRenderer
from rest_framework.utils.encoders import JSONEncoder


class ExactJSONEncoder(JSONEncoder):
    def default(self, obj):
        if isinstance(obj, Decimal):
            return str(obj)
        return super().default(obj)


class ExactJSONRenderer(JSONRenderer):
    encoder_class = ExactJSONEncoder
