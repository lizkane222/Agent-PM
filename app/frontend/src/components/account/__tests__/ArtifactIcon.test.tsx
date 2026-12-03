import { describe, it, expect } from "vitest";
import { render, fireEvent } from "@testing-library/react";
import { ArtifactIcon, ArtifactIconImg, CATALOG_BY_KEY, fileIconKeyFor } from "../ArtifactIcon";

describe("fileIconKeyFor", () => {
  it.each([
    ["application/pdf", "plan.pdf", "file_pdf"],
    ["", "Plan.PDF", "file_pdf"],
    ["image/png", "a.png", "file_image"],
    ["video/mp4", "clip.mp4", "file_video"],
    ["audio/mpeg", "song.mp3", "file_audio"],
    ["", "data.csv", "file_sheet"],
    ["", "deck.pptx", "file_slides"],
    ["", "bundle.zip", "file_archive"],
    ["", "main.py", "file_code"],
    ["text/plain", "notes.txt", "file_text"],
    ["", "memo.docx", "file_doc"],
    ["application/octet-stream", "blob.bin", "file_upload"],
  ])("%s / %s -> %s", (mime, name, expected) => {
    expect(fileIconKeyFor(mime, name)).toBe(expected);
  });
});

describe("ArtifactIcon precedence", () => {
  it("uses the uploaded image over everything else", () => {
    const { container } = render(
      <ArtifactIcon artifactType="link" mime="" name="Brand" url="https://slack.com/x" iconKey="slack" imageUrl="http://x/img.png" />,
    );
    expect(container.querySelector("img")!.getAttribute("src")).toBe("http://x/img.png");
  });

  it("uses the site's own favicon for an unrecognised link (never a third-party service)", () => {
    const { container } = render(
      <ArtifactIcon artifactType="link" mime="" name="Wiki" url="https://wiki.acme-corp.io/page?x=1" iconKey="link" />,
    );
    const src = container.querySelector("img")!.getAttribute("src")!;
    expect(src).toBe("https://wiki.acme-corp.io/favicon.ico");
    expect(src).not.toContain("google.com");
  });

  it("also uses the site's favicon when no icon key is stored", () => {
    const { container } = render(<ArtifactIcon artifactType="link" mime="" name="Wiki" url="https://example.org/a/b" iconKey="" />);
    expect(container.querySelector("img")!.getAttribute("src")).toBe("https://example.org/favicon.ico");
  });

  it("falls back to the link emoji when the site has no favicon", () => {
    const { container } = render(<ArtifactIcon artifactType="link" mime="" name="Wiki" url="https://wiki.acme-corp.io/page" iconKey="link" />);
    fireEvent.error(container.querySelector("img")!);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toBe("🔗");
  });

  it("an internal host keeps its port in the favicon url and is requested only from itself", () => {
    const { container } = render(<ArtifactIcon artifactType="link" mime="" name="Int" url="http://tools.corp.internal:8443/x" iconKey="link" />);
    expect(container.querySelector("img")!.getAttribute("src")).toBe("http://tools.corp.internal:8443/favicon.ico");
  });

  it("ArtifactIconImg shows the site's favicon for the generic link entry when given the url (picker, attachments)", () => {
    const { container } = render(<ArtifactIconImg entry={CATALOG_BY_KEY["link"]} size={14} url="https://wiki.acme-corp.io/p" />);
    expect(container.querySelector("img")!.getAttribute("src")).toBe("https://wiki.acme-corp.io/favicon.ico");
    fireEvent.error(container.querySelector("img")!);
    expect(container.textContent).toBe("🔗");
  });

  it("ArtifactIconImg keeps a recognised service's icon even when given a url", () => {
    const { container } = render(<ArtifactIconImg entry={CATALOG_BY_KEY["slack"]} size={14} url="https://acme.slack.com/x" />);
    expect(container.querySelector("img")!.getAttribute("src")).toContain("domain=slack.com");
  });

  it("ArtifactIconImg never requests a favicon for a non-http url", () => {
    const { container } = render(<ArtifactIconImg entry={CATALOG_BY_KEY["link"]} size={14} url="javascript:alert(1)" />);
    expect(container.querySelector("img")).toBeNull();
  });

  it("keeps a recognised service icon rather than a generic favicon", () => {
    const { container } = render(<ArtifactIcon artifactType="link" mime="" name="S" url="https://acme.slack.com/x" iconKey="slack" />);
    expect(container.querySelector("img")!.getAttribute("src")).toContain("domain=slack.com");
  });

  it("shows the link emoji when there is no usable url", () => {
    const { container } = render(<ArtifactIcon artifactType="link" mime="" name="x" url="not a url" iconKey="link" />);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toBe("🔗");
  });

  it("does not request a favicon for non-http schemes", () => {
    const { container } = render(<ArtifactIcon artifactType="link" mime="" name="x" url="javascript:alert(1)" iconKey="link" />);
    expect(container.querySelector("img")).toBeNull();
  });

  it("honours the file-type icon the user chose for a file", () => {
    const { container } = render(<ArtifactIcon artifactType="file" mime="application/pdf" name="a.pdf" iconKey="file_code" />);
    expect(container.textContent).toBe("</>");
  });

  it("guesses a file icon from the type when none was chosen", () => {
    const { container } = render(<ArtifactIcon artifactType="file" mime="application/pdf" name="a.pdf" iconKey="" />);
    expect(container.textContent).toBe("📕");
  });
});
