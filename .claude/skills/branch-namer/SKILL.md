---
name: branch-namer
description: Genera el nombre de rama git a partir de un ticket de YouTrack. Úsalo cuando el usuario pegue texto de un ticket y pida nombre de rama, branch name, cómo llamar la rama, o diga frases como "necesito una rama para este ticket" o "dame el branch".
model: claude-haiku-4-5-20251001
---

# Branch Namer — YouTrack → Git

## Convención
```
<tipo>/<ID>-<descripcion-kebab>
```

## Tipos
| Tipo | Cuándo |
|------|--------|
| `feature` | Nueva funcionalidad (default) |
| `fix` | Bug / error |
| `hotfix` | Fix urgente en producción |
| `chore` | Mantenimiento, deps, CI |
| `refactor` | Mejora sin cambio funcional |
| `docs` | Solo documentación |
| `test` | Tests |
| `spike` | Investigación / PoC |

## Reglas
- ID en MAYÚSCULAS (`PROJ-123`)
- Descripción en minúsculas, kebab-case, sin acentos (`á→a`, `é→e`, `ñ→n`)
- Sin caracteres especiales (`#`, `/`, `.`, `@`)
- Sin dobles guiones (`--`)
- Máx. 60 caracteres totales
- 3–6 palabras clave (omitir artículos, preposiciones)
- Si no hay ID, omítelo

## Respuesta

```
feature/PROJ-123-descripcion-corta

Tipo: feature — [razón en una línea]
```

Si hay ambigüedad de tipo, da 2 opciones con una línea de contexto cada una.