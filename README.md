# Skills de Nuke AI para Claude Code

Marketplace de plugins del equipo. Es público: cualquiera lo puede instalar.

## Instalar

En Claude Code:

```
/plugin marketplace add nuke-ai-labs/claude-skills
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

## Licencia

MIT. `seo-code-check` usa [`@capgo/seo-checker`](https://www.npmjs.com/package/@capgo/seo-checker) (MIT) como motor;
se descarga de npm al construir la imagen de Docker y no viene en este repo.
