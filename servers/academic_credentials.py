"""User-level credential store: load, save, tool-level availability, env overlay.

Credentials live outside the install directory so a published zero-credential package
never carries the author's keys. Availability is tool-level, not backend-level: tavily
works keyless for search and extract but returns 404 for crawl, map and research, so a
per-backend boolean would schedule tools that cannot work.
"""

import json
import os
import tempfile
from pathlib import Path

STORE_DIR = Path.home() / ".academic-research"
STORE_PATH = STORE_DIR / "credentials.json"

# Canonical name for the single shared contact email the setup page writes; the adapters
# resolve it through the ACADEMIC_CONTACT_EMAIL -> UNPAYWALL_EMAIL -> OPENALEX_DEFAULT_EMAIL chain.
CONTACT_EMAIL_ENV = "ACADEMIC_CONTACT_EMAIL"

# One row per backend. `any_of` lists the env var names the adapters read, transcribed from the
# sources; the first non-empty value satisfies it. `required` means the tool cannot work at all
# without one, otherwise a missing value only costs rate limit or coverage. `anonymous_tools`
# overrides `required` for the subset that works with no credential. `kind` drives the setup page
# ("key" | "email" | "none"). Apply URLs were verified live on 2026-12-12.
# Crossref has no row-level credential on purpose: its REST API needs no sign-up, and the shared
# contact email only moves it into the polite pool through the User-Agent.
SOURCES = {
    "openalex": {"label": "OpenAlex", "kind": "key", "any_of": ("OPENALEX_API_KEY",),
                 "required": False, "email_helps": False,
                 "apply_url": "https://help.openalex.org/api/authentication/"},
    "semantic-scholar": {"label": "Semantic Scholar", "kind": "key",
                         "any_of": ("SEMANTIC_SCHOLAR_API_KEY",), "required": False,
                         "email_helps": False,
                         "apply_url": "https://www.semanticscholar.org/product/api"},
    "pubmed": {"label": "PubMed", "kind": "key", "any_of": ("NCBI_API_KEY",), "required": False,
               "email_helps": False, "apply_url": "https://account.ncbi.nlm.nih.gov/"},
    "arxiv": {"label": "arXiv", "kind": "none", "any_of": (), "required": False,
              "email_helps": False, "apply_url": None},
    "crossref": {"label": "Crossref", "kind": "none", "any_of": (), "required": False,
                 "email_helps": True, "apply_url": None},
    "core": {"label": "CORE", "kind": "key", "any_of": ("CORE_API_KEY",), "required": True,
             "email_helps": False, "apply_url": "https://core.ac.uk/services/api"},
    "europepmc": {"label": "Europe PMC", "kind": "none", "any_of": (), "required": False,
                  "email_helps": False, "apply_url": None},
    "openaire": {"label": "OpenAIRE", "kind": "key", "any_of": ("OPENAIRE_REFRESH_TOKEN",),
                 "required": False, "email_helps": False,
                 "apply_url": "https://graph.openaire.eu/docs/apis/authentication/"},
    "datacite": {"label": "DataCite", "kind": "none", "any_of": (), "required": False,
                 "email_helps": False, "apply_url": None},
    "unpaywall": {"label": "Unpaywall", "kind": "email",
                  "any_of": ("ACADEMIC_CONTACT_EMAIL", "UNPAYWALL_EMAIL", "OPENALEX_DEFAULT_EMAIL"),
                  "required": True, "email_helps": True,
                  "apply_url": "https://unpaywall.org/products/api"},
    "opencitations": {"label": "OpenCitations", "kind": "key",
                      "any_of": ("OPENCITATIONS_ACCESS_TOKEN",), "required": False,
                      "email_helps": False, "apply_url": "https://opencitations.net/accesstoken"},
    "tavily": {"label": "Tavily", "kind": "key", "any_of": ("TAVILY_API_KEY",), "required": True,
               "anonymous_tools": ("tavily_search", "tavily_extract"), "email_helps": False,
               "apply_url": "https://tavily.com/"},
    "serper": {"label": "Serper", "kind": "key", "any_of": ("SERPER_API_KEY",), "required": True,
               "email_helps": False, "apply_url": "https://serper.dev/"},
}

# Hosts that receive the shared contact email. Every request made through academic_http carries it
# in the User-Agent ("AcademicResearchMCP/1.0 (mailto:...)"); Unpaywall additionally receives it as
# an `email` query parameter. Every backend is on that transport now, so this is the full list.
EMAIL_UA_HOSTS = (
    "api.core.ac.uk",
    "api.crossref.org",
    "api.datacite.org",
    "api.openaire.eu",
    "api.openalex.org",
    "api.opencitations.net",
    "api.semanticscholar.org",
    "api.tavily.com",
    "api.unpaywall.org",
    "eutils.ncbi.nlm.nih.gov",
    "export.arxiv.org",
    "google.serper.dev",
    "pmc.ncbi.nlm.nih.gov",
    "scrape.serper.dev",
    "services.openaire.eu",
    "www.ebi.ac.uk",
)
EMAIL_PARAM_HOSTS = ("api.unpaywall.org", "eutils.ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov")


def load():
    """Read the credential store. A missing or unreadable store is an empty store, never an error."""
    try:
        data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(credentials):
    """Write the credential store atomically so an interrupted write cannot truncate it."""
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=STORE_DIR, prefix=".credentials-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(credentials, handle, ensure_ascii=False, indent=2)
        # shortcut: Windows honours only the read-only bit here, so 0600 is not a real
        # POSIX permission on that platform; upgrade if the store ever holds shared secrets.
        os.chmod(tmp, 0o600)
        os.replace(tmp, STORE_PATH)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def invalidate_openaire_token_cache():
    """Drop rotated-token cache files so a newly saved store refresh token takes effect."""
    paths = [STORE_DIR / "openaire_token_cache.json"]
    override = os.environ.get("OPENAIRE_TOKEN_CACHE")
    if override and Path(override) not in paths:
        paths.append(Path(override))
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def resolve_env(backend):
    """Env overlay for one backend subprocess, taken from the credential store."""
    stored = load()
    names = (SOURCES.get(backend) or {}).get("any_of", ())
    return {name: str(stored[name]) for name in names if stored.get(name)}


def source_info(backend):
    """Presentation and apply metadata for one backend; unknown backends get a neutral row."""
    spec = SOURCES.get(backend) or {}
    return {
        "backend": backend,
        "label": spec.get("label", backend),
        "kind": spec.get("kind", "none"),
        "required": bool(spec.get("required", False)),
        "apply_url": spec.get("apply_url"),
        "email_helps": bool(spec.get("email_helps", False)),
        "env": tuple(spec.get("any_of", ())),
        "anonymous_tools": tuple(spec.get("anonymous_tools", ())),
    }


def writable_names():
    """Env names the setup page may write: the canonical contact email plus each primary name."""
    names = [CONTACT_EMAIL_ENV]
    for spec in SOURCES.values():
        primary = (spec.get("any_of") or (None,))[0]
        if primary and primary not in names:
            names.append(primary)
    return tuple(names)


def availability(routes):
    """Tool-level usability for the current credential state.

    `routes` maps public tool name -> backend name. Each entry reports one of three
    states: `ready` (works as configured), `degraded` (works, but a missing optional
    credential costs rate limit or coverage), `unconfigured` (cannot work at all).
    """
    stored = load()
    result = {}
    for tool, backend in routes.items():
        spec = SOURCES.get(backend) or {}
        names = spec.get("any_of", ())
        unset = tuple(n for n in names if not (stored.get(n) or os.environ.get(n)))
        # `any_of` means one name satisfies the chain, not every name.
        satisfied = not names or len(unset) < len(names)
        if satisfied or tool in spec.get("anonymous_tools", ()):
            state, missing = "ready", ()
        elif spec.get("required"):
            state, missing = "unconfigured", unset
        else:
            state, missing = "degraded", unset
        result[tool] = {"backend": backend, "state": state, "missing": missing}
    return result
