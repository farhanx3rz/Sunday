# Developer Guide: Registering New Capabilities in Sunday

When adding a new feature in future phases (e.g., Phase 4 Browser Automation, Phase 5 Email Integration), **do not edit `self_model.py` or a central prompt**. Instead, register your capability with `CapabilityRegistry`:

## Example: Adding `browser.automation`

```python
from sunday.cognition.capability_registry import get_capability_registry

def register_browser_capability() -> None:
    registry = get_capability_registry()
    registry.register(
        {
            "id": "browser.automation",
            "name": "Browser Automation",
            "description": "Navigate websites and perform approved browser operations.",
            "category": "automation",
            "version": "1.0.0",
            "provider": "sunday.browser",
            "tools": ["browser.navigate", "browser.click", "browser.extract"],
            "dependencies": ["browser_runtime"],
            "permissions": ["browser_access"],
            "requires_approval": True,
            "offline_supported": False,
        },
        allow_update=True,
    )
```

## Checklist for Future Phases
- [ ] Choose a unique dot-separated `id` (e.g. `communication.email`).
- [ ] Declare `dependencies` matching `SystemHealthMonitor` dependency IDs (or report passive signals via `get_system_health_monitor().record_passive_signal(...)`).
- [ ] Set `requires_approval` and `permissions` accurately — registration never grants permissions.
- [ ] Set `offline_supported=False` if the capability requires internet/cloud access so Offline Lock automatically enforces it.
- [ ] Add integration tests verifying discovery, Offline Lock enforcement, and failure/recovery transitions.
