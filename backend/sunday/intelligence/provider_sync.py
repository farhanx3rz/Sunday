"""Provider catalog synchronization mixin for ModelGateway."""

from typing import List, Optional

from .model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from .providers.openai_compatible import (
    DeepSeekProvider,
    GeminiProvider,
    GrokProvider,
    MyGpuProvider,
    NvidiaProvider,
    SenseNovaProvider,
)


class ModelGatewayProviderSyncMixin:
    """Catalog synchronization methods for configured local and cloud providers."""

    def sync_sensenova_models(self) -> List[ModelEntry]:
        """Synchronize local SenseNova catalog entries."""
        for existing in list(self.catalog.list_by_provider("sensenova")):
            self.catalog.remove(existing.id)

        entries = [
            ModelEntry(
                id=f"sensenova:{model_name}",
                name=model_name,
                provider="sensenova",
                capabilities=SenseNovaProvider.infer_capabilities(model_name),
                is_local=True,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
                context_window=8192,
                input_modalities=["text"],
                estimated_vram_mb=4200,
                metadata_source="configured",
                metadata=SenseNovaProvider.infer_metadata(model_name),
            )
            for model_name in SenseNovaProvider.DEFAULT_MODELS
        ]
        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("sensenova")
        return entries

    def sync_nvidia_models(self, discovered_models: Optional[List[ModelEntry]] = None) -> List[ModelEntry]:
        """Synchronize NVIDIA NIM catalog entries with configured credentials."""
        for existing in list(self.catalog.list_by_provider("nvidia")):
            self.catalog.remove(existing.id)

        if discovered_models is None:
            entries = [
                ModelEntry(
                    id=f"nvidia:{model_name}",
                    name=model_name,
                    provider="nvidia",
                    capabilities=NvidiaProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=131072,
                    input_modalities=(
                        ["text", "image"]
                        if ModelCapability.VISION in NvidiaProvider.infer_capabilities(model_name)
                        else ["text"]
                    ),
                    metadata_source="provider",
                    metadata=NvidiaProvider.infer_metadata(model_name),
                )
                for model_name in NvidiaProvider.DEFAULT_MODELS
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("nvidia")
        return entries

    def sync_deepseek_models(self, selected_model: Optional[str] = None) -> List[ModelEntry]:
        """Synchronize DeepSeek catalog with ONLY the selected Flash/Pro model."""
        for existing in list(self.catalog.list_by_provider("deepseek")):
            self.catalog.remove(existing.id)

        chosen = DeepSeekProvider.normalize_selected_model(selected_model)
        self._provider_selected_models["deepseek"] = chosen
        entry = ModelEntry(
            id=f"deepseek:{chosen}",
            name=chosen,
            provider="deepseek",
            capabilities=DeepSeekProvider.infer_capabilities(chosen),
            is_local=False,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
            context_window=1_000_000 if chosen == "deepseek-flash" else 65536,
            input_modalities=["text"],
            metadata_source="provider",
            metadata=DeepSeekProvider.infer_metadata(chosen),
        )
        self.register_model(entry)
        self.cooldown_manager.clear("deepseek")
        return [entry]

    def sync_gemini_models(
        self,
        discovered_models: Optional[List[ModelEntry]] = None,
        selected_model: Optional[str] = None,
    ) -> List[ModelEntry]:
        """Synchronize Google Gemini catalog entries with configured credentials."""
        for existing in list(self.catalog.list_by_provider("gemini")):
            self.catalog.remove(existing.id)

        if selected_model:
            self._provider_selected_models["gemini"] = GeminiProvider.normalize_selected_model(selected_model)

        if discovered_models is None:
            model_names = list(GeminiProvider.DEFAULT_MODELS)
            chosen = self._provider_selected_models.get("gemini")
            if chosen and chosen not in model_names:
                model_names.insert(0, chosen)
            entries = [
                ModelEntry(
                    id=f"gemini:{model_name}",
                    name=model_name,
                    provider="gemini",
                    capabilities=GeminiProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=1048576,
                    input_modalities=["text", "image"],
                    metadata_source="provider",
                    metadata=GeminiProvider.infer_metadata(model_name),
                )
                for model_name in model_names
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("gemini")
        return entries

    def sync_all_configured_online_providers(self) -> None:
        """Ensure all configured online providers are synced into the catalog for stacking."""
        if self.credential_resolver.has_api_key("grok") and not self.catalog.list_by_provider("grok"):
            self.sync_grok_models()
        if self.credential_resolver.has_api_key("nvidia") and not self.catalog.list_by_provider("nvidia"):
            self.sync_nvidia_models()
        if self.credential_resolver.has_api_key("deepseek") and not self.catalog.list_by_provider("deepseek"):
            selected_ds = self._provider_selected_models.get("deepseek") or (
                self.preferences.preferred_model
                if self.preferences.preferred_provider == "deepseek"
                else None
            )
            self.sync_deepseek_models(selected_model=selected_ds)
        if self.credential_resolver.has_api_key("gemini") and not self.catalog.list_by_provider("gemini"):
            selected_gem = self._provider_selected_models.get("gemini") or (
                self.preferences.preferred_model
                if self.preferences.preferred_provider == "gemini"
                else None
            )
            self.sync_gemini_models(selected_model=selected_gem)
        if (
            self.credential_resolver.has_api_key("my_gpu")
            and self.credential_resolver.get_base_url("my_gpu")
            and not self.catalog.list_by_provider("my_gpu")
        ):
            selected_mg = self._provider_selected_models.get("my_gpu") or (
                self.preferences.preferred_model
                if self.preferences.preferred_provider == "my_gpu"
                else None
            )
            self.sync_my_gpu_models(selected_model=selected_mg)

    def sync_my_gpu_models(
        self,
        discovered_models: Optional[List[ModelEntry]] = None,
        selected_model: Optional[str] = None,
    ) -> List[ModelEntry]:
        """Synchronize My GPU catalog entries from discovered or cached models (no network call)."""
        for existing in list(self.catalog.list_by_provider("my_gpu")):
            self.catalog.remove(existing.id)

        if selected_model and selected_model.strip():
            self._provider_selected_models["my_gpu"] = selected_model.strip()

        if discovered_models is None:
            cached = self.credential_resolver.get_cached_models("my_gpu")
            model_names = list(cached) if cached else list(MyGpuProvider.DEFAULT_MODELS)
            chosen = self._provider_selected_models.get("my_gpu")
            if chosen and chosen not in model_names:
                model_names.insert(0, chosen)
            entries = [
                ModelEntry(
                    id=f"my_gpu:{model_name}",
                    name=model_name,
                    provider="my_gpu",
                    capabilities=MyGpuProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=1_000_000 if chosen == "deepseek-flash" else 65536,
                    input_modalities=["text"],
                    metadata_source="provider",
                    metadata=MyGpuProvider.infer_metadata(model_name),
                )
                for model_name in model_names
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("my_gpu")
        return entries

    def sync_grok_models(self, discovered_models: Optional[List[ModelEntry]] = None) -> List[ModelEntry]:
        """Synchronize xAI Grok catalog entries with configured credentials."""
        for existing in list(self.catalog.list_by_provider("grok")):
            self.catalog.remove(existing.id)

        if discovered_models is None:
            entries = [
                ModelEntry(
                    id=f"grok:{model_name}",
                    name=model_name,
                    provider="grok",
                    capabilities=GrokProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=131072,
                    input_modalities=(
                        ["text", "image"]
                        if ModelCapability.VISION in GrokProvider.infer_capabilities(model_name)
                        else ["text"]
                    ),
                    metadata_source="provider",
                    metadata=GrokProvider.infer_metadata(model_name),
                )
                for model_name in GrokProvider.DEFAULT_MODELS
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("grok")
        return entries

    def clear_provider_models(self, provider_name: str) -> None:
        """Remove all catalog entries registered for the given provider."""
        target = provider_name.strip().lower()
        for existing in list(self.catalog.list_by_provider(target)):
            self.catalog.remove(existing.id)
