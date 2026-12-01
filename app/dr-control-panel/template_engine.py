"""Shared Jinja2 template engine configuration.

Provides a Jinja2Templates-compatible wrapper that:
1. Disables the LRU cache to avoid Jinja2 3.1.6 + Python 3.14 incompatibility
2. Supports both old and new Starlette TemplateResponse calling conventions

Old convention (Starlette <1.0):
    templates.TemplateResponse("name.html", {"request": req, "key": val})

New convention (Starlette 1.0+):
    templates.TemplateResponse(request, "name.html", context={"key": val})

This wrapper detects which convention is being used and adapts accordingly.
"""

from pathlib import Path
from typing import Any, Mapping

from fastapi import Request
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask
from starlette.templating import _TemplateResponse

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


class CompatibleTemplates(Jinja2Templates):
    """Jinja2Templates subclass with backward-compatible TemplateResponse.

    Handles both old-style (name, context_dict) and new-style
    (request, name, context=dict) calling conventions.
    """

    def __init__(self, directory: str):
        super().__init__(directory=directory)
        # Disable template caching to avoid Python 3.14 + Jinja2 3.1.6
        # LRU cache incompatibility (unhashable types in cache key).
        self.env.cache = None

    def TemplateResponse(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> _TemplateResponse:
        """Render a template supporting both old and new calling conventions.

        Detects the calling convention based on argument types:
        - If first arg is a string: old convention (name, context_dict, ...)
        - If first arg is a Request: new convention (request, name, context=...)
        """
        if args and isinstance(args[0], str):
            # Old convention: TemplateResponse("name.html", {"request": req, ...})
            name = args[0]
            context = args[1] if len(args) > 1 else kwargs.get("context", {})
            status_code = kwargs.get("status_code", 200)
            headers = kwargs.get("headers", None)
            media_type = kwargs.get("media_type", None)
            background = kwargs.get("background", None)

            request = context.get("request")
            if request is None:
                raise ValueError("context must include 'request' key")

            template = self.get_template(name)
            return _TemplateResponse(
                template,
                context,
                status_code=status_code,
                headers=headers,
                media_type=media_type,
                background=background,
            )
        else:
            # New convention: TemplateResponse(request, "name.html", context={...})
            return super().TemplateResponse(*args, **kwargs)

    def get_template(self, name: str):
        """Load a template bypassing the cache."""
        if self.env.loader is None:
            raise TypeError("no loader for this environment specified")
        return self.env.loader.load(self.env, name, self.env.make_globals(None))


templates = CompatibleTemplates(directory=str(TEMPLATES_DIR))
