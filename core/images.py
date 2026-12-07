# core/images.py — pictures sent by the app as data: URLs (the company logo, photos of expense bills). Only PNG, JPEG
# and WebP, size-capped, and the bytes must really be that kind of picture (not a renamed file).
import base64
import binascii
import re

from rest_framework import serializers

IMAGE_RE = re.compile(r'^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})$')
SIGNATURES = {
    'png': lambda raw: raw.startswith(b'\x89PNG\r\n\x1a\n'),
    'jpeg': lambda raw: raw.startswith(b'\xff\xd8\xff'),
    'webp': lambda raw: raw[:4] == b'RIFF' and raw[8:12] == b'WEBP',
}


def check_image(value, what, max_bytes):
    """'' for no picture; otherwise the data URL, checked. `what` names it in the messages ('logo', 'bill photo')."""
    if not value:
        return ''
    match = IMAGE_RE.match(value)
    if not match:
        raise serializers.ValidationError(f'The {what} must be a PNG, JPEG or WebP picture.')
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise serializers.ValidationError(f'The {what} picture is damaged. Please choose it again.') from exc
    if len(raw) > max_bytes:
        raise serializers.ValidationError(f'The {what} is bigger than {max_bytes // 1024} KB. Please use a smaller picture.')
    if not SIGNATURES[match.group(1)](raw):
        raise serializers.ValidationError(f'The {what} file is not a real picture.')
    return value
