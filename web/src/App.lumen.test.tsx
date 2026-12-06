import { useEffect } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import fixture from "./__fixtures__/phase4-secondary-source.json";
import type { NVImage } from "@niivue/niivue";
import type { LumenRouteHandoff } from "./lumenRoutes";
import App from "./App";

const source = fixture.metadata;
const state = {
  case_id: source.case_id,
  title: "Synthetic Lumen app tracer",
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
vi.mock("./LumenReplayPanel", () => ({ default: () => <div /> }));
vi.mock("./LumenInteractivePanel", () => ({ default: () => <div /> }));
vi.mock("./LumenAccessPanel", () => ({
  default: ({
    onSendToCArm,
  }: {
    onSendToCArm?: (handoff: LumenRouteHandoff) => void;
  }) => (
    <section aria-label="Lumen access routes mock">
      <button
        type="button"
        onClick={() =>
          onSendToCArm?.({
            identityKey: "mock-key",
            routeRank: 1,
            path: [
              [0, 0, 4],
              [0, 0, 16],
            ],
            isocenter: [0, 0, 10],
            primaryDeg: 25,
            secondaryDeg: -10,
            angleLabel: "LAO 25.0 / CAU 10.0",
            focusKind: "worst_junction",
          })
        }
      >
        Send mock route
      </button>
    </section>
  ),
}));
vi.mock("./CArmStudio", () => ({
  default: ({
    lumenHandoff,
    onConsumeLumenHandoff,
  }: {
    lumenHandoff?: LumenRouteHandoff | null;
    onConsumeLumenHandoff?: () => void;
  }) => (
    <section aria-label="C-arm mock">
      <span>
        {lumenHandoff
          ? `Handoff #${lumenHandoff.routeRank} ${lumenHandoff.angleLabel}`
          : "No handoff"}
      </span>
      <button type="button" onClick={() => onConsumeLumenHandoff?.()}>
        Consume handoff
      </button>
    </section>
  ),
}));

afterEach(() => {
  cleanup();
  localStorage.clear();
});

test("App wires LumenAccessPanel route handoff into CArmStudio and exposes nav link", async () => {
  render(<App />);
  const bytes = Uint8Array.from(atob(fixture.nifti_base64), (c) =>
    c.charCodeAt(0),
  ).buffer;
  const file = new File([bytes], "synthetic-cta.nii.gz");
  Object.defineProperty(file, "arrayBuffer", { value: async () => bytes });
  fireEvent.change(screen.getByLabelText("Open CTA volume"), {
    target: { files: [file] },
  });

  await screen.findByRole("region", { name: "Lumen access routes mock" });
  expect(screen.getByRole("link", { name: "Access routes" })).toHaveAttribute(
    "href",
    "#lumen-access-routes",
  );
  expect(screen.getByText("No handoff")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Send mock route" }));
  expect(
    screen.getByText("Handoff #1 LAO 25.0 / CAU 10.0"),
  ).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Consume handoff" }));
  expect(screen.getByText("No handoff")).toBeInTheDocument();
});
