# e2e/urls.py — used only by the automated browser test (e2e_browser.py): the real API, plus the built web app served
# from the same address, so the test drives exactly what the staff will use. Never used by the live system.
import os
from pathlib import Path

from django.http import FileResponse, Http404
from django.urls import re_path
from django.views.static import serve

from config.urls import urlpatterns as api_urlpatterns


def web_app(request, path=''):
    root = Path(os.environ['E2E_DIST'])
    target = (root / path).resolve()
    if path and target.is_file() and root.resolve() in target.parents:
        return serve(request, path, document_root=str(root))
    if path.startswith('api/'):
        raise Http404
    return FileResponse(open(root / 'index.html', 'rb'), content_type='text/html; charset=utf-8')   # the app's own pages


urlpatterns = [*api_urlpatterns, re_path(r'^(?P<path>.*)$', web_app)]
