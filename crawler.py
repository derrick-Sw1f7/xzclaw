from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable
from urllib import robotparser
from urllib.parse import urljoin, urlsplit, urlunsplit

try:
    from playwright.async_api import BrowserContext, Page, TimeoutError, async_playwright
except ImportError as exc:
    raise SystemExit(
        "Missing dependency 'playwright'. Run 'pip install -r requirements.txt' "
        "and 'python -m playwright install chromium' first."
    ) from exc


DEFAULT_WAIT_UNTIL = "domcontentloaded"
VALID_WAIT_UNTIL = {"commit", "domcontentloaded", "load", "networkidle"}


@dataclass(slots=True)
class CrawlTask:
    url: str
    depth: int
    parent: str | None = None
    archive: bool = True


@dataclass(slots=True)
class CrawlConfig:
    seed_urls: list[str] = field(default_factory=list)
    article_ids: list[str | int] = field(default_factory=list)
    article_ids_file: str | None = None
    article_url_template: str = "https://xz.aliyun.com/news/{id}"
    discovery_entry_urls: list[str] = field(default_factory=list)
    url_file: str | None = None
    allowed_domains: list[str] = field(default_factory=list)
    allowed_url_prefixes: list[str] = field(default_factory=list)
    allowed_url_patterns: list[str] = field(default_factory=list)
    storage_dir: str = "archives"
    log_file: str = "crawler.log"
    max_depth: int = 1
    max_pages: int = 100
    concurrency: int = 2
    per_domain_delay_seconds: float = 2.0
    navigation_timeout_ms: int = 30000
    network_idle_timeout_ms: int = 5000
    post_navigation_wait_ms: int = 1500
    retries: int = 3
    retry_backoff_seconds: float = 2.0
    discover_links: bool = True
    respect_robots_txt: bool = True
    headless: bool = True
    auto_scroll: bool = True
    wait_until: str = DEFAULT_WAIT_UNTIL
    user_agent: str | None = None
    storage_state_path: str | None = None

    @classmethod
    def from_mapping(cls, raw: dict) -> "CrawlConfig":
        config = cls(**raw)
        config.validate()
        return config

    def validate(self) -> None:
        if self.max_depth < 0:
            raise ValueError("max_depth must be >= 0")
        if self.max_pages <= 0:
            raise ValueError("max_pages must be > 0")
        if self.concurrency <= 0:
            raise ValueError("concurrency must be > 0")
        if self.per_domain_delay_seconds < 0:
            raise ValueError("per_domain_delay_seconds must be >= 0")
        if self.navigation_timeout_ms <= 0:
            raise ValueError("navigation_timeout_ms must be > 0")
        if self.network_idle_timeout_ms < 0:
            raise ValueError("network_idle_timeout_ms must be >= 0")
        if self.post_navigation_wait_ms < 0:
            raise ValueError("post_navigation_wait_ms must be >= 0")
        if self.retries <= 0:
            raise ValueError("retries must be > 0")
        if self.retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be >= 0")
        if self.wait_until not in VALID_WAIT_UNTIL:
            raise ValueError(
                f"wait_until must be one of: {', '.join(sorted(VALID_WAIT_UNTIL))}"
            )
        if "{id}" not in self.article_url_template:
            raise ValueError("article_url_template must contain the '{id}' placeholder")
        for pattern in self.allowed_url_patterns:
            re.compile(pattern)


def load_config(path: Path) -> CrawlConfig:
    path = path.resolve()
    base_dir = path.parent
    raw = json.loads(path.read_text(encoding="utf-8"))
    config = CrawlConfig.from_mapping(raw)
    config.storage_dir = str(resolve_config_path(config.storage_dir, base_dir))
    config.log_file = str(resolve_config_path(config.log_file, base_dir))
    if config.storage_state_path:
        config.storage_state_path = str(resolve_config_path(config.storage_state_path, base_dir))
    if config.article_ids_file:
        config.article_ids_file = str(resolve_config_path(config.article_ids_file, base_dir))
        config.article_ids.extend(load_id_file(Path(config.article_ids_file)))
    if config.url_file:
        config.url_file = str(resolve_config_path(config.url_file, base_dir))
        config.seed_urls.extend(load_url_file(Path(config.url_file)))
    config.seed_urls.extend(build_article_urls(config.article_ids, config.article_url_template))
    config.seed_urls = [url for url in (canonicalize_url(item) for item in config.seed_urls) if url]
    config.discovery_entry_urls = [
        url for url in (canonicalize_url(item) for item in config.discovery_entry_urls) if url
    ]
    if not config.seed_urls and not config.discovery_entry_urls:
        raise ValueError(
            "No URLs were provided. Set seed_urls/url_file or discovery_entry_urls in the config"
        )
    if not config.allowed_domains:
        all_urls = [*config.seed_urls, *config.discovery_entry_urls]
        config.allowed_domains = sorted({urlsplit(url).hostname or "" for url in all_urls})
    config.allowed_domains = [domain.lower() for domain in config.allowed_domains if domain]
    config.allowed_url_prefixes = [
        prefix
        for prefix in (canonicalize_url(item) for item in config.allowed_url_prefixes)
        if prefix
    ]
    return config


def load_url_file(path: Path) -> list[str]:
    urls: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        urls.append(value)
    return urls


def load_id_file(path: Path) -> list[str]:
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        ids.append(value)
    return ids


def build_article_urls(article_ids: Iterable[str | int], template: str) -> list[str]:
    urls: list[str] = []
    for raw_id in article_ids:
        article_id = str(raw_id).strip()
        if not article_id:
            continue
        urls.append(template.format(id=article_id))
    return urls


def resolve_config_path(raw_path: str, base_dir: Path) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def setup_logging(log_file: Path) -> logging.Logger:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("crawler")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)

    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    return logger


def canonicalize_url(url: str) -> str | None:
    parsed = urlsplit(url.strip())
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    path = parsed.path or "/"
    return urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            path,
            parsed.query,
            "",
        )
    )


def slugify(value: str, fallback: str = "page") -> str:
    clean = re.sub(r"\s+", "-", value.strip())
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "-", clean)
    clean = re.sub(r"-{2,}", "-", clean).strip("-._")
    return clean[:80] or fallback


def output_path_for(url: str, title: str, output_dir: Path) -> Path:
    parsed = urlsplit(url)
    stem_source = title or parsed.path.strip("/").replace("/", "-") or "index"
    host_slug = slugify(parsed.netloc, fallback="site")
    title_slug = slugify(stem_source, fallback="page")
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
    return output_dir / f"{host_slug}__{title_slug}__{digest}.mhtml"


def host_allowed(hostname: str | None, allowed_domains: Iterable[str]) -> bool:
    if not hostname:
        return False
    hostname = hostname.lower()
    for domain in allowed_domains:
        if hostname == domain or hostname.endswith(f".{domain}"):
            return True
    return False


def url_allowed_by_prefix(url: str, allowed_prefixes: Iterable[str]) -> bool:
    prefixes = list(allowed_prefixes)
    if not prefixes:
        return True
    normalized_url = canonicalize_url(url)
    if not normalized_url:
        return False
    for prefix in prefixes:
        trimmed = prefix.rstrip("/")
        if normalized_url == prefix or normalized_url == trimmed:
            return True
        if normalized_url.startswith(f"{trimmed}/"):
            return True
    return False


def url_allowed_by_patterns(url: str, allowed_patterns: Iterable[str]) -> bool:
    patterns = list(allowed_patterns)
    if not patterns:
        return True
    for pattern in patterns:
        if re.fullmatch(pattern, url):
            return True
    return False


class DomainThrottle:
    def __init__(self, delay_seconds: float) -> None:
        self.delay_seconds = delay_seconds
        self._last_access: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def wait(self, url: str) -> None:
        if self.delay_seconds <= 0:
            return
        hostname = urlsplit(url).hostname or "default"
        lock = self._locks.setdefault(hostname, asyncio.Lock())
        async with lock:
            elapsed = time.monotonic() - self._last_access.get(hostname, 0.0)
            remaining = self.delay_seconds - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)
            self._last_access[hostname] = time.monotonic()


class RobotsCache:
    def __init__(self, logger: logging.Logger, user_agent: str | None) -> None:
        self.logger = logger
        self.user_agent = user_agent or "*"
        self._cache: dict[str, robotparser.RobotFileParser | None] = {}
        self._lock = asyncio.Lock()

    async def allowed(self, url: str) -> bool:
        parsed = urlsplit(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        async with self._lock:
            if origin not in self._cache:
                self._cache[origin] = await asyncio.to_thread(self._read_parser, origin)
            parser = self._cache[origin]
        if parser is None:
            return True
        return parser.can_fetch(self.user_agent, url)

    def _read_parser(self, origin: str) -> robotparser.RobotFileParser | None:
        parser = robotparser.RobotFileParser()
        parser.set_url(urljoin(origin, "/robots.txt"))
        try:
            parser.read()
            return parser
        except Exception as exc:
            self.logger.warning("Failed to read robots.txt for %s: %s", origin, exc)
            return None


class MhtmlCrawler:
    def __init__(self, config: CrawlConfig, logger: logging.Logger) -> None:
        self.config = config
        self.logger = logger
        self.output_dir = Path(config.storage_dir).resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.queue: asyncio.Queue[CrawlTask | None] = asyncio.Queue()
        self.seen_urls: set[str] = set()
        self.state_lock = asyncio.Lock()
        self.throttle = DomainThrottle(config.per_domain_delay_seconds)
        self.robots = RobotsCache(logger, config.user_agent)
        self.success_count = 0
        self.failure_count = 0
        self.context: BrowserContext | None = None

    async def run(self) -> None:
        for url in self.config.seed_urls:
            await self.enqueue(url, depth=0, parent=None, archive=True)
        for url in self.config.discovery_entry_urls:
            await self.enqueue(url, depth=0, parent=None, archive=False, skip_pattern_check=True)

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=self.config.headless)
            context_args = {
                "java_script_enabled": True,
                "accept_downloads": False,
            }
            if self.config.user_agent:
                context_args["user_agent"] = self.config.user_agent
            if self.config.storage_state_path and Path(self.config.storage_state_path).exists():
                context_args["storage_state"] = self.config.storage_state_path

            self.context = await browser.new_context(**context_args)

            workers = [
                asyncio.create_task(self.worker(worker_id))
                for worker_id in range(self.config.concurrency)
            ]

            await self.queue.join()
            for _ in workers:
                await self.queue.put(None)
            await asyncio.gather(*workers)

            if self.config.storage_state_path:
                Path(self.config.storage_state_path).parent.mkdir(parents=True, exist_ok=True)
                await self.context.storage_state(path=self.config.storage_state_path)

            await self.context.close()
            await browser.close()

        self.logger.info(
            "Finished crawl: success=%s failure=%s output_dir=%s",
            self.success_count,
            self.failure_count,
            self.output_dir,
        )

    async def enqueue(
        self,
        url: str,
        depth: int,
        parent: str | None,
        archive: bool,
        skip_pattern_check: bool = False,
    ) -> bool:
        normalized = canonicalize_url(url)
        if not normalized:
            return False
        parsed = urlsplit(normalized)
        if not host_allowed(parsed.hostname, self.config.allowed_domains):
            return False
        if not url_allowed_by_prefix(normalized, self.config.allowed_url_prefixes):
            return False
        if not skip_pattern_check and not url_allowed_by_patterns(
            normalized, self.config.allowed_url_patterns
        ):
            return False
        if depth > self.config.max_depth:
            return False
        if self.config.respect_robots_txt and not await self.robots.allowed(normalized):
            self.logger.info("Skipped by robots.txt: %s", normalized)
            return False

        async with self.state_lock:
            if normalized in self.seen_urls:
                return False
            if len(self.seen_urls) >= self.config.max_pages:
                return False
            self.seen_urls.add(normalized)
            await self.queue.put(
                CrawlTask(url=normalized, depth=depth, parent=parent, archive=archive)
            )
            return True

    async def worker(self, worker_id: int) -> None:
        while True:
            task = await self.queue.get()
            if task is None:
                self.queue.task_done()
                return
            try:
                await self.process_task(task, worker_id)
            except Exception as exc:
                self.failure_count += 1
                self.logger.exception("Worker %s failed for %s: %s", worker_id, task.url, exc)
            finally:
                self.queue.task_done()

    async def process_task(self, task: CrawlTask, worker_id: int) -> None:
        if self.context is None:
            raise RuntimeError("Browser context was not initialized")

        page = await self.context.new_page()
        try:
            title = ""
            links: list[str] = []
            output_path: Path | None = None
            for attempt in range(1, self.config.retries + 1):
                try:
                    await self.throttle.wait(task.url)
                    self.logger.info(
                        "Worker %s visiting depth=%s attempt=%s archive=%s url=%s",
                        worker_id,
                        task.depth,
                        attempt,
                        task.archive,
                        task.url,
                    )
                    response = await page.goto(
                        task.url,
                        wait_until=self.config.wait_until,
                        timeout=self.config.navigation_timeout_ms,
                    )
                    if response is not None and response.status >= 400:
                        raise RuntimeError(f"HTTP status {response.status}")

                    if self.config.network_idle_timeout_ms > 0:
                        try:
                            await page.wait_for_load_state(
                                "networkidle",
                                timeout=self.config.network_idle_timeout_ms,
                            )
                        except TimeoutError:
                            self.logger.info("networkidle wait timed out for %s", task.url)

                    await wait_for_page_ready(page, self.config.post_navigation_wait_ms, self.logger)

                    if self.config.auto_scroll:
                        await auto_scroll(page)

                    if task.archive:
                        title = await safe_title(page)
                        mhtml = await capture_mhtml(self.context, page)
                        output_path = output_path_for(task.url, title, self.output_dir)
                        # Preserve the exact CRLF structure emitted by Chromium.
                        output_path.write_bytes(mhtml.encode("utf-8"))

                    if self.config.discover_links and task.depth < self.config.max_depth:
                        links = await extract_links(
                            page,
                            task.url,
                            self.config.allowed_domains,
                            self.config.allowed_url_prefixes,
                            self.config.allowed_url_patterns,
                        )
                    break
                except Exception as exc:
                    if attempt >= self.config.retries:
                        raise
                    delay_seconds = self.config.retry_backoff_seconds * attempt
                    self.logger.warning(
                        "Retrying url=%s after error=%s delay=%ss",
                        task.url,
                        exc,
                        delay_seconds,
                    )
                    await asyncio.sleep(delay_seconds)

            self.success_count += 1
            if task.archive:
                self.logger.info(
                    "Saved url=%s title=%s file=%s",
                    task.url,
                    title or "<no-title>",
                    output_path,
                )
            else:
                self.logger.info("Discovered links from entry url=%s count=%s", task.url, len(links))

            for link in links:
                await self.enqueue(link, depth=task.depth + 1, parent=task.url, archive=True)
        finally:
            await page.close()


async def safe_title(page: Page) -> str:
    try:
        title = (await page.title()).strip()
        return title
    except Exception:
        return ""


async def wait_for_page_ready(page: Page, post_navigation_wait_ms: int, logger: logging.Logger) -> None:
    for _ in range(3):
        if not await looks_like_waf_challenge(page):
            break
        logger.info("Detected challenge page, waiting for reload: %s", page.url)
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
        except TimeoutError:
            logger.info("Challenge reload wait timed out for %s", page.url)
            break
        await page.wait_for_timeout(1000)

    if post_navigation_wait_ms > 0:
        await page.wait_for_timeout(post_navigation_wait_ms)


async def looks_like_waf_challenge(page: Page) -> bool:
    try:
        return await page.evaluate(
            """() => {
                const text = document.body ? document.body.innerText : '';
                return Boolean(
                    document.querySelector('meta[name="aliyun_waf_aa"]') ||
                    document.querySelector('#renderData') ||
                    text.includes('acw_sc__v2')
                );
            }"""
        )
    except Exception:
        return False


async def auto_scroll(page: Page) -> None:
    await page.evaluate(
        """async () => {
            const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
            let previousHeight = -1;
            for (let index = 0; index < 20; index += 1) {
                const currentHeight = document.body.scrollHeight;
                window.scrollTo(0, currentHeight);
                await delay(250);
                if (currentHeight === previousHeight) {
                    break;
                }
                previousHeight = currentHeight;
            }
            window.scrollTo(0, 0);
        }"""
    )


async def capture_mhtml(context: BrowserContext, page: Page) -> str:
    session = await context.new_cdp_session(page)
    snapshot = await session.send("Page.captureSnapshot", {"format": "mhtml"})
    return snapshot["data"]


async def extract_links(
    page: Page,
    base_url: str,
    allowed_domains: Iterable[str],
    allowed_prefixes: Iterable[str],
    allowed_patterns: Iterable[str],
) -> list[str]:
    hrefs = await page.eval_on_selector_all(
        "a[href]",
        """nodes => nodes
            .map((node) => node.getAttribute("href"))
            .filter((href) => typeof href === "string" && href.trim().length > 0)
        """,
    )
    discovered: set[str] = set()
    for href in hrefs:
        joined = canonicalize_url(urljoin(base_url, href))
        if not joined:
            continue
        parsed = urlsplit(joined)
        if host_allowed(parsed.hostname, allowed_domains) and url_allowed_by_prefix(
            joined, allowed_prefixes
        ) and url_allowed_by_patterns(
            joined, allowed_patterns
        ):
            discovered.add(joined)
    return sorted(discovered)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Archive authorized web pages to MHTML using a Chromium renderer."
    )
    parser.add_argument(
        "--config",
        default="config.example.json",
        help="Path to the JSON configuration file.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    log_path = Path(config.log_file).resolve()
    logger = setup_logging(log_path)
    logger.info("Loaded config from %s", config_path)
    crawler = MhtmlCrawler(config, logger)
    asyncio.run(crawler.run())
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
