# Seldinger Planner

A CTA-first planning workspace for image-guided procedures: a local backend that keeps cases and runs the workers, and a browser app that shows the images and what was measured on them.

## trust levels
- browser (outside): pages open in the operator's browser, the app's own and any other
- model (outside): the language model behind the product agent, and the tool calls it returns
- served reference (outside): reference metadata and bytes as the browser app receives them
- workspace: cases, measurements, notes and their revisions in the local store
- viewer: what the browser app has verified and shows

## invariants
