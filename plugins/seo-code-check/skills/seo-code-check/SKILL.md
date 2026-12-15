---
name: seo-code-check
description: Revisa el sitio ya compilado (la carpeta dist, o un servidor local si el sitio se genera en el servidor) y encuentra los errores técnicos de SEO que después aparecen en Search Console — redirect temporal en la raíz, previews de pages.dev sin noindex, 404 que responde 200, canónica que apunta a la portada, sitemap incoherente, ausente o sin anunciar, enlaces internos que dan 404, datos estructurados incompletos. Sale con 0 si está limpio y con 1 si hay hallazgos. Úsalo siempre antes de publicar o desplegar un sitio web (Astro, Cloudflare Pages, sitios con servidor propio), al tocar _redirects, _headers, robots.txt, el sitemap, las canónicas, hreflang o el JSON-LD, y al corregir algo que salió en Search Console, aunque no lo pidan con ese nombre («¿ya se puede subir?», «revisa el SEO antes del deploy», «salió un error de indexación»).
---

# seo-code-check

Un comando que lee el sitio compilado y lista solo los errores técnicos que Google termina reportando.
No da notas ni puntajes: cada hallazgo dice el archivo, qué está mal, por qué le importa a Google y
cómo se corrige. Si no hay hallazgos, el sitio se puede publicar en lo que a estas reglas toca.

## Cuándo correrlo

- **Antes de publicar**: después del build, sobre la carpeta compilada.
- **Al corregir algo de Search Console**: corre primero para ver el hallazgo, corrige, y vuelve a
  correr hasta que salga limpio. Si Search Console reportó algo que este comando no ve, eso es un
  patrón nuevo (ver «Agregar un patrón»).

## Cómo correrlo

`SKILL` es la carpeta de este skill.

```bash
# Sitio estático (Astro + Cloudflare Pages): después del build
python3 SKILL/scripts/seo_check.py dist

# Sitio que se genera en el servidor (no deja HTML en dist): con el servidor local arriba
python3 SKILL/scripts/seo_check.py --url http://127.0.0.1:4321

# Páginas ya guardadas de un servidor (lo que deja --keep): se pasa la carpeta, sin --url
python3 SKILL/scripts/seo_check.py --url http://127.0.0.1:4321 --keep paginas   # carpeta nueva o vacía
python3 SKILL/scripts/seo_check.py paginas
```

Opciones: `--json` (para procesarlo), `--keep <carpeta>` (con `--url`, conserva las páginas
guardadas), `--no-engine` (solo las comprobaciones propias), `--require-engine` (falla si Docker no
está), `--platform cloudflare-pages|server|other`. Una carpeta se revisa como `cloudflare-pages`
salvo que se diga otra cosa (con `--platform` o en `seo-code-check.json`); con `--url`, y con una
carpeta de páginas guardadas (trae `_snapshot.json`), es `server`.
P2 y la falta de `404.html` solo aplican a Cloudflare Pages: si el sitio estático va a otro
hospedaje, usa `--platform other`.

Salida: **0** limpio · **1** hay hallazgos · **2** el revisor no pudo correr (configuración inválida,
carpeta sin HTML, motor roto). Un 2 nunca significa «limpio».

**Modo `--url`.** Solo acepta direcciones locales (esta máquina o un contenedor suyo): recorre el sitemap y los enlaces internos, guarda
las páginas y revisa eso. Ve lo que el servidor contesta de verdad (el estado de `/`, y si una
dirección inventada responde 404, y qué enlaces internos dan 404). Lo que venga de un CMS simulado
o vacío no se revisa: levanta el servidor con datos parecidos a los reales si quieres cubrir esas
páginas. Una página que responde 5xx no se guarda ni se revisa: si el sitio la enlaza sale como
hallazgo de P8.

**Docker.** Las reglas `SEO…` las corre un paquete de terceros (`@capgo/seo-checker@0.0.13`, versión
y hash fijos) dentro de Docker, sin red y con el sitio en solo lectura; la primera vez construye la
imagen (necesita red esa única vez). Si Docker no está, corren solo las comprobaciones `P…` y la
salida lo dice con «SIN MOTOR»: en ese caso no afirmes que los datos estructurados ni el sitemap
quedaron revisados.

## Cómo leer el resultado

```
[P1.redirects] _redirects:12
  Qué:       «/» redirige a /en con un 302 temporal.
  Por qué:   Con un redirect temporal Google sigue indexando «/» y trata la dirección de destino…
  Corregir:  Cambia el estado a 301 en _redirects: «/ /en 301».
```

Si un hallazgo contradice algo hecho a propósito (un comentario en `_redirects` que defiende el
302, un `noindex` que pone un middleware), no lo ignores en silencio: o se corrige, o se declara la
excepción con su motivo (ver «Excepciones»).

El archivo es el de la carpeta compilada; corrige la fuente que lo genera (el layout, la plantilla
del sitemap, `public/_redirects`), vuelve a compilar y vuelve a correr. Las líneas «nota:» dicen qué
**no** se revisó; léelas antes de dar el sitio por bueno.

## Qué revisa y por qué

| Regla | Qué detecta | Por qué importa |
|---|---|---|
| P1 | `/` redirige con 302/303/307, o es una página de salto con meta refresh, hacia la dirección que el sitio declara oficial | Google sigue indexando `/` y trata la oficial como duplicada |
| P2 | El alias y los preview de `*.pages.dev` no llevan `X-Robots-Tag: noindex` en `_headers` | Google puede indexar esa copia del sitio |
| P3 | Sin `404.html` en Cloudflare Pages; o, con `--url`, una dirección inventada no responde 404 | Cada dirección inexistente es un «soft 404» que Google rastrea y reporta |
| P4 | El destino de `/`, `x-default`, las canónicas y el sitemap no dicen lo mismo; o el sitemap escribe una dirección de otra forma que su canónica (`www`, `http`, barra final, `.html`) | Con señales contradictorias Google elige por su cuenta la versión que indexa, y reporta la otra como alternativa o como redirección |
| P5 | Una página que no es la portada declara la portada como canónica (un hallazgo por página) | Esa página sale del índice |
| P6 | Los `lastmod` del sitemap (todos, o los de las páginas fijas) son la hora en que se generó | Google deja de creerle a `lastmod` en todo el sitio |
| P7 | El sitemap no es XML válido | Google lo rechaza completo |
| P8 | Con `--url` (o sobre las páginas que guardó): una dirección que el sitio enlaza o lista en su sitemap responde 404, o con error del servidor (5xx) | Sale en Search Console como «No se ha encontrado (404)» o «Error del servidor (5xx)», y la página destino no recibe el enlace |
| SEO00232 | `Product`, `Offer` o `Event` sin sus campos obligatorios | No hay resultado enriquecido y sale como error en Search Console |
| SEO00094 | Varias páginas declaran la misma canónica | Solo una se indexa |
| SEO01158 | El sitio no trae sitemap | Google tarda en descubrir páginas nuevas |
| SEO01155 | `robots.txt` no anuncia el sitemap | Los buscadores no lo encuentran solos |

El motor emite más de mil reglas; todo lo demás se descarta a propósito porque en nuestros sitios
es relleno (imágenes sin ancho, etiquetas sociales) que entierra lo que sí rompe la indexación.

## Excepciones

Si una regla no aplica a un sitio, se declara en `seo-code-check.json` junto a la carpeta compilada
(en la raíz del proyecto, no dentro de `dist`, para que no se publique). El comando lo busca en la
carpeta desde donde se corre y en la carpeta madre de la que se revisa; o se le dice con `--config`:

```json
{
  "ignore": [
    { "rule": "P2", "reason": "El noindex de pages.dev lo pone functions/_middleware.ts, no _headers." }
  ]
}
```

`reason` es obligatorio: una excepción sin motivo no se distingue de un error olvidado, y el comando
se niega a correr (salida 2). `rule` acepta la regla (`P2`) o una comprobación (`P2.pages-dev-alias`);
`file` es opcional y acota la excepción al archivo que nombra el hallazgo (el que sale entre corchetes y dos puntos: `about/index.html`, `sitemap.xml`); las demás páginas siguen marcándose. Lo silenciado sigue saliendo en el reporte con su motivo, y
si una excepción ya no silencia nada el reporte pide quitarla. Hay un ejemplo en
`seo-code-check.example.json`. Antes de declarar una excepción, comprueba que el motivo sea cierto
(por ejemplo, que el middleware de verdad ponga el encabezado).

## Agregar un patrón

Un patrón entra cuando un error real de Search Console se pudo haber visto en el sitio compilado.
Siempre con su caso roto y su caso sano, porque sin el roto no se sabe si detecta y sin el sano no se
sabe si da falsos avisos:

1. Crea `tests/cases/<regla>-<nombre>/` con `case.json` y una carpeta por variante. Cada variante es
   `tests/base` + `shared/` + su carpeta; pon solo los archivos que cambian. Datos **sintéticos**
   (`example.com`, textos inventados): nunca HTML copiado de un cliente.
2. Corre `python3 tests/run.py <nombre>` y confirma que la variante rota **falla** todavía.
3. Escribe la comprobación en `scripts/seocheck/checks.py` y regístrala en `CHECKS` con su id. El
   mensaje lleva qué, por qué le importa a Google y cómo se corrige.
4. `python3 tests/run.py` (todos pasan) y `python3 tests/mutation.py` (quitar tu comprobación pone
   rojo algún caso). Agrega la fila a la tabla de arriba.

## Qué no cubre

- **Posiciones, clics, impresiones y qué páginas indexó Google**: eso solo lo sabe Google; se ve en
  Search Console (skill `search-console-data-review`).
- **El sitio ya publicado**: aquí se revisa lo que se va a subir. Reglas del panel de Cloudflare
  (www↔apex), Functions y middleware no están en la carpeta compilada.
- **Contenido y redacción** (títulos, descripciones, intención de búsqueda): `seo-audit` y
  `seo-page-audit`.
- **El cambio antes del commit**: `seo-check` lee el diff y avisa; este comando es el que frena la
  publicación con un código de salida.
- **Páginas con `noindex` listadas en el sitemap y `Disallow` en `robots.txt`**: no se revisan;
  si Search Console reporta «Enviada, marcada como noindex», es un patrón por agregar.
- **Un sitemap que lista otro dominio** se ignora (sus direcciones no son de este sitio), y un
  `_headers` que nombra otro proyecto de `pages.dev` cuenta como cubierto: el comando no sabe cómo
  se llama el proyecto real.
- **Canónicas relativas con el sitemap en `http://`**: la forma se compara contra la dirección del
  sitemap, así que ese caso sale limpio.
- **Canónica duplicada en más de tres páginas**: el motor nombra tres; las demás salen como
  «y N más» y aparecen al corregir las primeras.
- **Límites de P6.** Solo marca dos patrones; cualquier otro sale limpio:
  - **Todas** las direcciones con la misma fecha: tres o más si lleva hora (con hasta 60 segundos de
    diferencia), o diez o más si va sin hora y está a no más de dos días del archivo del sitemap.
  - **Una parte**, tres o más, con la hora en que se escribió el archivo: a menos de 10 minutos si
    lleva milisegundos distintos de cero (un `new Date()`), o a menos de 90 segundos si va en
    segundos enteros.

  Por eso **no ve** las páginas fijas con la fecha de hoy **sin hora** mezcladas con artículos de
  fecha real, sean cuantas sean: revisa a mano la plantilla del sitemap si usa solo el día. Y puede
  marcar fechas legítimas: un sitio chico creado en un solo commit, uno de diez o más páginas
  lanzado hoy o ayer, o tres páginas de un commit hecho segundos antes de compilar. Si es tu caso,
  declara la excepción con ese motivo.
- **Enlaces rotos en una carpeta estática**: P8 solo corre con `--url` o sobre páginas
  guardadas con `--keep`, porque en la carpeta no se sabe qué contestará el servidor (redirects,
  Functions). Para un sitio estático, sírvelo en local y corre con `--url` si quieres esa
  comprobación.
- El motor ignora HTML de menos de 500 bytes; el reporte nombra las páginas que quedaron fuera.

## Pruebas

```bash
python3 tests/run.py        # cada regla: un sitio roto que debe fallar y uno sano que debe pasar
python3 tests/mutation.py   # quita cada comprobación y confirma que algún caso se pone rojo
```
