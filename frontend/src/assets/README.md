# Assets

Static assets for The Vault front end.

## Structure

    assets/
      brand/            Logo and mark, as React SVG components
        VaultMark.tsx   The aperture glyph, single source for the icon
        VaultLogo.tsx   The two approved lockups
      fonts/            Self-hosted font files, see note below

## Fonts are self-hosted, deliberately

The interface uses Inter and JetBrains Mono. Both are loaded from
`public/fonts` rather than from Google Fonts, for one binding reason: The
Vault runs on-premise and the internal path must make no outbound requests.
A `fonts.googleapis.com` link in `index.html` would be an outbound request on
every cold load, from a machine whose whole point is that it does not phone
out. It would also fail on a LAN-only deployment.

Download once, commit the woff2 files, and never add a CDN font link:

    public/fonts/InterVariable.woff2
    public/fonts/InterVariable-Italic.woff2
    public/fonts/JetBrainsMono[wght].woff2

The `@font-face` declarations live in `index.html` so they are discovered in
the initial HTML parse rather than after the CSS loads.

## Icons

Icons come from `lucide-react` as a dependency, not as files here. Do not
add SVG icon files: one icon source keeps stroke weight and optical size
consistent, and tree-shaking keeps the bundle small.

## Raster assets

Avoid them. The only raster asset that belongs here is a favicon fallback and
an OG image if the login page ever needs one. Everything else should be vector
so it survives dark mode, high DPI and colour inheritance.
