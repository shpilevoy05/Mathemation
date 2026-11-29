# KaTeX 0.16.11 (vendored)

Source: npm `katex@0.16.11`, tarball sha512
`RQrI8rlHY92OLf3rho/Ts8i/XvjgguEjOkO1BEXcU3N8BqPpSzBNwV/G0Ukr+P/l3ivvJUE/Fa/CwbS6HesGNQ==`
(matches the registry `integrity`). License: MIT, see `LICENSE`.

Copied unchanged: `dist/katex.min.js`, `dist/katex.min.css`,
`dist/contrib/auto-render.min.js`, `dist/fonts/*.woff2`. The `.woff`/`.ttf`
fallbacks are not shipped: every supported browser loads `.woff2` first. If the
project ever switches to `ManifestStaticFilesStorage`, either copy them too or
strip their `url()`s from the CSS, otherwise `collectstatic` fails.
