"""Compose filesystem and optional read-only source adapters."""
from app.sources.access import SourceAccess
from app.sources.filesystem import FilesystemAdapter
from app.sources.photokit import PhotoKitAdapter


class SourceAdapters:
    def __init__(self, registry, settings):
        self.registry = registry
        self.photokit = None
        self.access = None
        values = (settings.photokit_origin, settings.photokit_token_file, settings.photokit_access_hash_file,
                  settings.photokit_store_id)
        if any(values):
            if not all(values):
                raise ValueError("PhotoKit source requires origin, store ID, token file and access hash file")
            if any(s.name == PhotoKitAdapter.name for s in registry.list_all()):
                raise ValueError("PhotoKit source name conflicts with a filesystem source")
            self.photokit = PhotoKitAdapter(settings.photokit_origin, settings.photokit_token_file,
                                            settings.photokit_store_id, settings.photokit_ca_file)
            self.access = SourceAccess(settings.photokit_access_hash_file)

    def filesystem(self, source):
        return FilesystemAdapter(source)

    def visible_photokit(self, request):
        from fastapi import HTTPException
        try:
            return self.photokit if self.access and self.access.allowed(request) else None
        except HTTPException:
            return None

    def require_photokit(self, request):
        if not self.photokit:
            from fastapi import HTTPException
            raise HTTPException(404, "PhotoKit source not configured")
        self.access.require(request)
        return self.photokit
