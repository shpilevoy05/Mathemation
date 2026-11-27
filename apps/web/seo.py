"""Cheap, cacheable search-engine discovery endpoints."""

from django.conf import settings
from django.http import HttpResponse
from django.urls import reverse
from django.utils.html import escape
from django.views.decorators.cache import cache_page
from django.views.decorators.http import require_GET


PUBLIC_SITEMAP_ROUTES = (
    "dashboard",
    "demo_dashboard",
    "demo_parent",
    "pricing",
    "legal_privacy",
    "legal_terms",
    "signup",
)


def public_url(request, path: str) -> str:
    """Build an absolute public URL independently of proxy request metadata."""
    if settings.PUBLIC_SITE_URL:
        return f"{settings.PUBLIC_SITE_URL}{path}"
    return request.build_absolute_uri(path)


@require_GET
@cache_page(60 * 60 * 24)
def robots_txt(request):
    sitemap_url = public_url(request, reverse("sitemap"))
    lines = [
        "User-agent: *",
        "Allow: /",
        "Disallow: /admin/",
        "Disallow: /api/",
        "Disallow: /panel/",
        "Disallow: /studio/",
        "Disallow: /account/",
        "Disallow: /demo/api/",
        f"Sitemap: {sitemap_url}",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


@require_GET
@cache_page(60 * 60 * 24)
def sitemap_xml(request):
    locations = [
        escape(public_url(request, reverse(route)))
        for route in PUBLIC_SITEMAP_ROUTES
    ]
    urls = "".join(f"<url><loc>{location}</loc></url>" for location in locations)
    body = f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    return HttpResponse(body, content_type="application/xml; charset=utf-8")
