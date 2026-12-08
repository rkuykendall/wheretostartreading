import html
import json
import re
import markdown
from typing import Optional, Tuple

from django.core.cache import cache
from django.urls import reverse
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from django.utils.safestring import mark_safe

from simple_history.models import HistoricalRecords


MARKUP_CHOICES = [
    ["markdown", "Markdown"],
    ["html", "HTML"],
]

AFFILIATE_ID = "wtsr-20"
RE_ASIN = re.compile(r"ASIN[ ]([0-9A-Z]{10})")
RE_ASINP = re.compile(r"<ASINP[ ]([0-9A-Z]{10})[ ]?([^>]*)>[ ](.*)")
TWITTER_AT = re.compile(r"@([A-Za-z0-9_]+)")
OFFSITE_LINKS = re.compile(r'href=["\']http')
ASIN_LINKS = re.compile(r'href="https://www.amazon.com/dp/([0-9A-Z]{10})')


def asin_to_url(asin):
    return "https://www.amazon.com/dp/{}/?tag={}".format(asin, AFFILIATE_ID)


class AmazonProduct(models.Model):
    """Lightweight cache of Amazon product image URLs by ASIN."""

    asin = models.CharField(max_length=10, unique=True)
    title = models.CharField(max_length=255, null=True, blank=True)
    image_url = models.URLField(max_length=500, null=True, blank=True)
    image_url_2x = models.URLField(max_length=500, null=True, blank=True)
    last_fetched_at = models.DateTimeField(null=True, blank=True)
    fetch_status = models.CharField(max_length=50, null=True, blank=True)

    def __str__(self):
        return f"{self.asin}"

    class Meta:
        indexes = [models.Index(fields=["asin"])]


IMAGE_REFRESH_DAYS = 30  # refresh a known image this often
MISS_RETRY_DAYS = 7  # retry an ASIN with no image this often
_CACHE_MISS = "miss"  # cache sentinel; cache.get() can't distinguish a stored None


def _cache_key(asin: str) -> str:
    return f"asin-images:{asin}"


def _row_data(ap: "AmazonProduct") -> Tuple[str, str, Optional[str]]:
    return (ap.image_url, ap.image_url_2x or ap.image_url, ap.title)


def _age_days(ap: "AmazonProduct") -> Optional[int]:
    if not ap.last_fetched_at:
        return None
    return (timezone.now() - ap.last_fetched_at).days


def fetch_images(asin: str) -> Optional[dict]:
    """Ask each image source in turn: PA-API, then Open Library."""
    from . import amazon_api, openlibrary

    for fetch in (amazon_api.fetch_paapi_images, openlibrary.fetch_openlibrary_images):
        try:
            fetched = fetch(asin)
        except Exception:
            fetched = None
        if fetched and fetched.get("image_url"):
            return fetched
    return None


def _store_asin_images(
    asin: str, image_url: Optional[str], image_url_2x: Optional[str], title: Optional[str], status: str
) -> Optional[Tuple[str, str, Optional[str]]]:
    """Record a fetch attempt. A failed fetch (no image_url) never erases a known image."""
    try:
        ap, _ = AmazonProduct.objects.get_or_create(asin=asin)
        if image_url:
            ap.image_url = image_url
            ap.image_url_2x = image_url_2x
            ap.fetch_status = status
        else:
            ap.fetch_status = "ok" if ap.image_url else status
        if title:
            ap.title = title
        ap.last_fetched_at = timezone.now()
        ap.save()
        if ap.image_url:
            data = _row_data(ap)
            cache.set(_cache_key(asin), data, 60 * 60)
            return data
        cache.set(_cache_key(asin), _CACHE_MISS, 60 * 60)
    except Exception:
        pass
    return None


def get_asin_image_urls(asin: str) -> Optional[Tuple[str, str, Optional[str]]]:
    """Resolve image URLs for an ASIN using cache, then DB, then image sources; returns (src, src2x, title)."""
    cached = cache.get(_cache_key(asin))
    if cached == _CACHE_MISS:
        return None
    if cached:
        return cached

    try:
        ap = AmazonProduct.objects.filter(asin=asin).first()
    except Exception:
        ap = None

    if ap:
        age = _age_days(ap)
        limit = IMAGE_REFRESH_DAYS if ap.image_url else MISS_RETRY_DAYS
        if age is not None and age <= limit:
            if ap.image_url:
                data = _row_data(ap)
                cache.set(_cache_key(asin), data, 60 * 60)
                return data
            cache.set(_cache_key(asin), _CACHE_MISS, 60 * 60)
            return None

    try:
        fetched = fetch_images(asin)
    except Exception:
        fetched = None
    if fetched:
        return _store_asin_images(
            asin,
            fetched.get("image_url"),
            fetched.get("image_url_2x"),
            fetched.get("title"),
            status="ok",
        )
    # Keeps any previously known image and returns it.
    return _store_asin_images(asin, None, None, None, status="miss")


def get_thumbnail(asin, alt, idx=None):
        asin_formatted = "#{idx}: ".format(idx=idx) if idx else ""

        # Try to resolve images via stored/fetched URLs
        resolved = get_asin_image_urls(asin)
        if resolved:
                src, src2x, title = resolved
                alt_text = alt or title or "Amazon product"
                return """
        <a href="{url}" title="{alt}">
        <div class="card card-amazon" style="width: 10rem;">
            <div class="blocked-wrapper">
                <p class="blocked-message">Amazon cover images may be blocked by Ad Block</p>
                <img class="card-img-top" src="{src}" data-2x="{src2x}" alt="{alt}" loading="lazy" decoding="async" />
            </div>
            <div class="card-asin">{asin_formatted}{alt}</div>
        </div>
        </a>
                """.format(
                        asin_formatted=asin_formatted,
                        url=asin_to_url(asin),
                        src=src,
                        src2x=src2x or src,
                        alt=alt_text,
                )

        # Fallback: a cover-sized placeholder showing the book's full title
        try:
                title = AmazonProduct.objects.filter(asin=asin).values_list("title", flat=True).first()
        except Exception:
                title = None
        alt = alt or title or "Amazon product"
        return """
        <a href="{url}" title="{alt}">
        <div class="card card-amazon" style="width: 10rem;">
            <div class="cover-placeholder">
                <span class="cover-placeholder-title">{title}</span>
                <span class="cover-placeholder-cta">View on Amazon</span>
            </div>
            <div class="card-asin">{asin_formatted}{alt}</div>
        </div>
        </a>
                """.format(
                asin_formatted=asin_formatted,
                url=asin_to_url(asin),
                alt=html.escape(alt),
                title=html.escape(title or alt),
        )


def asinline_to_thumbnail(line, idx):
    params = [s.strip() for s in line.split(" ")[1:]]
    asin = params.pop(0)
    alt = " ".join(params)

    return get_thumbnail(asin, alt, idx)


def asinpline_to_paragraph(line):
    result = RE_ASINP.match(line)
    asin = result.group(1)
    alt = result.group(2)
    text = markdown.markdown(result.group(3))

    return """
<div class="asin-p">
  <div class="asin-p-left">
    {thumbnail}
  </div>
  <div class="asin-p-right">{text}</div>
</div>
""".format(
        thumbnail=get_thumbnail(asin, alt),
        text=text,
    )


def process_asin_thumbnails(content):
    lines = content.split("\n")
    new_lines = []
    deck_started = False
    idx = 1

    for line in lines:
        if RE_ASIN.match(line):
            if not deck_started:
                idx = 1
                new_lines.append('<div class="card-deck">')
                deck_started = True

            new_lines.append(asinline_to_thumbnail(line, idx))
            idx += 1

        else:
            if deck_started:
                new_lines.append("</div>")
                deck_started = False

            new_lines.append(line)

    if deck_started:
        new_lines.append("</div>")

    return "\n".join(new_lines)


def process_asin_paragraphs(content):
    return "\n".join(
        [
            line if not RE_ASINP.match(line) else asinpline_to_paragraph(line)
            for line in content.split("\n")
        ]
    )


def process_asin_links(content):
    content = RE_ASIN.sub(lambda m: asin_to_url(m.group(1)), content)

    return content


def process_twitter_links(content):
    content = TWITTER_AT.sub(
        lambda m: "https://twitter.com/{}".format(m.group(1)), content
    )

    return content


def process_link_targets(content):
    content = OFFSITE_LINKS.sub(
        lambda m: 'target="_blank" {}'.format(m.group(0)), content
    )

    return content


def process_asin_tracking(content):
    content = ASIN_LINKS.sub(
        lambda m: "onClick=\"trackAsinClick('{}')\" {}".format(m.group(1), m.group(0)),
        content,
    )

    return content


class Article(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)
    published_at = models.DateTimeField(null=True, blank=True)
    history = HistoricalRecords()

    markup = models.CharField(
        max_length=10,
        choices=MARKUP_CHOICES,
        default="markdown",
    )

    title = models.CharField("Title", max_length=255)
    title_short = models.CharField("Short title", max_length=255, null=True, blank=True)
    image = models.CharField("Image", max_length=255, null=True, blank=True)
    slug = models.SlugField("Slug", unique=True, max_length=255)
    credit = models.CharField(
        "Credit", max_length=255, default="Written by Robert Kuykendall"
    )
    description = models.CharField("Description", max_length=160, null=True, blank=True)
    content = models.TextField("Content")
    disqus_src = models.TextField("Disqus override source", null=True, blank=True)

    class Meta:
        ordering = ["-published_at", "-modified_at"]

    def __unicode__(self):
        return self.title

    def __str__(self):
        published = "Unpublished: " if not self.published_at else ""
        return "{}{}".format(published, self.title)

    @property
    def published(self):
        return self.published_at is not None

    @property
    def content_html(self):
        content = self.content
        content = process_asin_thumbnails(content)
        content = process_asin_paragraphs(content)
        content = process_asin_links(content)
        content = process_twitter_links(content)

        if self.markup == "markdown":
            content = markdown.markdown(content)

        content = process_link_targets(content)
        content = process_asin_tracking(content)

        return content

    @property
    def related(self, num=4):
        return list(
            Article.objects.filter(published_at__lte=timezone.now())
            .exclude(id=self.id)
            .order_by("?")
        )[:num]

    @property
    def structured_data(self):
        """schema.org Article + breadcrumb, built only from existing fields."""
        article = {
            "@type": "Article",
            "headline": self.title,
            "url": self.canonical_url,
            "mainEntityOfPage": self.canonical_url,
            "dateModified": self.modified_at.isoformat(),
            "author": {"@type": "Person", "name": "Robert Kuykendall"},
            "publisher": {
                "@type": "Organization",
                "name": "Where to Start Reading",
                "url": "https://wheretostartreading.com/",
            },
        }
        if self.published_at:
            article["datePublished"] = self.published_at.isoformat()
        if self.description:
            article["description"] = self.description
        if self.image:
            article["image"] = self.image
        breadcrumb = {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {
                    "@type": "ListItem",
                    "position": 1,
                    "name": "Where to Start Reading",
                    "item": "https://wheretostartreading.com/",
                },
                {
                    "@type": "ListItem",
                    "position": 2,
                    "name": self.title_short or self.title,
                    "item": self.canonical_url,
                },
            ],
        }
        return {"@context": "https://schema.org", "@graph": [article, breadcrumb]}

    @property
    def structured_data_json(self):
        # Escape <, > and & so article text can never close the script tag.
        data = json.dumps(self.structured_data)
        data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        return mark_safe(data)

    @property
    def canonical_url(self):
        return "https://wheretostartreading.com/articles/{}/".format(self.slug)

    def get_absolute_url(self):
        return reverse("article", args=[self.slug])


@receiver(post_save, sender=Article)
def post_article_save(sender, instance, **kwargs):
    """
    Clear the page cache when an article is saved. Cover lookups save
    AmazonProduct rows while pages render, so clearing on every model save
    wiped the whole cache during ordinary traffic.
    """
    cache.clear()
