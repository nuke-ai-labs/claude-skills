# Skills de Nuke AI para Claude Code

Marketplace de plugins del equipo.

## Instalar

En Claude Code:

```
/plugin marketplace add RomanshkVolkov/nuke-ai-claude-skills
/plugin install seo-code-check@nuke-ai
```

Para recibir cambios: `/plugin marketplace update nuke-ai`.

## Plugins

| Plugin | Qué hace |
|---|---|
| `seo-code-check` | Revisa el SEO técnico de un sitio compilado antes de publicarlo. Necesita Python 3 y Docker |

## Agregar una skill

Una carpeta en `plugins/<nombre>/` con `.claude-plugin/plugin.json` y `skills/<nombre>/SKILL.md`, y su entrada en
`.claude-plugin/marketplace.json`. Sube la versión del plugin cuando cambies algo. Nada de datos de clientes.
