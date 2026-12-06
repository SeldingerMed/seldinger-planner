import { useEffect } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import fixture from "./__fixtures__/phase4-secondary-source.json";
import type { NVImage } from "@niivue/niivue";
import type { LumenReplayCArmOverlay } from "./lumenReplay";
import App from "./App";

const source = fixture.metadata;
const state = {
  case_id: source.case_id,
  title: "Synthetic Lumen interactive app tracer",
  image_sha256: source.image_sha256,
  artifact_version: "1",
  spatial_units: "mm" as const,
  dimensions: source.dimensions,
  spacing_mm: source.spacing_mm,
  source_url: null,
  notes: "",
  measurements: [],
};
const native = {} as NVImage;

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  restoreOrCreateCase: vi.fn(async () => state),
}));
vi.mock("./nativeCaseSource", () => ({
  findNativeCaseSource: vi.fn(async () => source),
}));
vi.mock("./Viewer", () => ({
  default: ({
    file,
    onLoaded,
    onNativeVolume,
  }: {
    file: File;
    onLoaded: (info: unknown) => void;
    onNativeVolume: (v: unknown) => void;
  }) => {
    useEffect(() => {
      onNativeVolume({ file, image: native });
      onLoaded({
        dimensions: source.dimensions,
        spacing_mm: source.spacing_mm,
        spatial_units: "mm",
      });
    }, [file]);
    return <div>Native viewer ready</div>;
  },
}));
vi.mock("./ReformatStudio", () => ({ default: () => <div /> }));
vi.mock("./ProjectionOverlayStudio", () => ({ default: () => <div /> }));
vi.mock("./AbdominalOverlayPanel", () => ({ default: () => <div /> }));
vi.mock("./CoronaryCorrespondencePanel", () => ({ default: () => <div /> }));
vi.mock("./LumenAccessPanel", () => ({ default: () => <div /> }));
vi.mock("./LumenReplayPanel", () => ({
  default: ({
    onOverlayCArm,
  }: {
    onOverlayCArm?: (overlay: LumenReplayCArmOverlay | null) => void;
  }) => (
    <button
      type="button"
      onClick={() =>
        onOverlayCArm?.({
          identityKey: "mock-key",
          step: 7,
          wire: [
            [0, 0, 2],
            [0, 0, 9],
          ],
          wallN: 0.11,
          offRoute: false,
        })
      }
    >
      Overlay replay wire
    </button>
  ),
}));
vi.mock("./LumenInteractivePanel", () => ({
  default: ({
    onOverlayCArm,
  }: {
    onOverlayCArm?: (overlay: LumenReplayCArmOverlay | null) => void;
  }) => (
    <section aria-label="Lumen interactive mock">
      <button
        type="button"
        onClick={() =>
          onOverlayCArm?.({
            identityKey: "mock-key",
            step: 22,
            wire: [
              [0, 0, 4],
              [0, 0, 18],
            ],
            wallN: 0.425,
            offRoute: true,
          })
        }
      >
        Overlay live wire
      </button>
      <button type="button" onClick={() => onOverlayCArm?.(null)}>
        Clear live wire
      </button>
    </section>
  ),
}));
vi.mock("./CArmStudio", () => ({
  default: ({
    lumenReplayOverlay,
  }: {
    lumenReplayOverlay?: LumenReplayCArmOverlay | null;
  }) => (
    <section aria-label="C-arm interactive mock">
      <span>
        {lumenReplayOverlay
          ? `Wire overlay step ${lumenReplayOverlay.step} (${lumenReplayOverlay.wallN.toFixed(3)} N)`
          : "No wire overlay"}
      </span>
    </section>
  ),
}));

afterEach(() => {
  cleanup();
  localStorage.clear();
});

test("App exposes Interactive nav link and prioritizes live wire overlay over replay overlay", async () => {
  render(<App />);
  const bytes = Uint8Array.from(atob(fixture.nifti_base64), (c) =>
    c.charCodeAt(0),
  ).buffer;
  const file = new File([bytes], "synthetic-cta.nii.gz");
  Object.defineProperty(file, "arrayBuffer", { value: async () => bytes });
  fireEvent.change(screen.getByLabelText("Open CTA volume"), {
    target: { files: [file] },
  });

  await screen.findByText("Native viewer ready");
  const navLink = await screen.findByRole("link", { name: "Interactive nav" });
  expect(navLink.getAttribute("href")).toBe("#lumen-interactive-nav");
  expect(screen.getByText("No wire overlay")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Overlay replay wire" }));
  expect(screen.getByText("Wire overlay step 7 (0.110 N)")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Overlay live wire" }));
  expect(screen.getByText("Wire overlay step 22 (0.425 N)")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Clear live wire" }));
  expect(screen.getByText("Wire overlay step 7 (0.110 N)")).toBeTruthy();
});
