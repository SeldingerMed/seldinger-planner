# Browser app

The browser app: the CTA viewer, the planning panels and the clients that load and verify what the backend serves.

## entrances
- reference: reference metadata and bytes fetched from the backend are checked before the viewer opens them
  handler: loadReferenceVolume in web/src/reference.ts
  trust: served reference

## invariants
- reference bytes are hash checked: Reference bytes are accepted only when their SHA-256 equals the hash their metadata declares.
  over: a reference volume whose metadata declares a hash its bytes do not have
  via: refuses changed image bytes before accepting a reference
  because: bytes that differ from the curated public case would be shown as that case, with its citation and license
  crossing: served reference -> viewer
  entrances: reference
  refuted: dropped the hash comparison -> 'refuses changed image bytes before accepting a reference' went red (2026-12-05)
  kinds: none
- reference stays with its image: Reference surfaces are bound to a case only when the reference names that case and the hash of its image.
  over: a reference requested for the right case with another image's hash
  via: does not bind reference geometry to another image
  because: surfaces drawn over an image they were not curated on look like a finding and are in the wrong place
  refuted: dropped the image hash comparison -> 'does not bind reference geometry to another image' went red (2026-12-05)
  kinds: none
- reference routes stay in scope: A reference whose surface URL is not the exact route of its case and revision is refused before anything is fetched.
  over: both surfaces of a reference pointed at another site
  via: checks exact case and revision routes before mesh fetches
  because: a URL taken from served metadata would otherwise make the browser fetch from wherever the metadata says
  refuted: dropped the exact-route check -> 'checks exact case and revision routes before mesh fetches' went red (2026-12-05)
  kinds: none
