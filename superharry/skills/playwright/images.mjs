export function isCommonsSearch(value) {
  const target = new URL(value);
  return target.origin === "https://commons.wikimedia.org" && target.pathname === "/w/api.php"
    && target.searchParams.get("generator") === "search" && target.searchParams.get("gsrnamespace") === "6";
}

export function commonsImages(body, validHttpUrl) {
  const result = JSON.parse(body);
  if (result?.error) throw new Error("Commons image search failed");
  const images = new Set();
  const pages = result?.query?.pages ?? [];
  for (const page of pages.sort((a, b) => a.index - b.index)) {
    const info = page?.imageinfo?.[0];
    if (!["image/jpeg", "image/png"].includes(info?.mime)) continue;
    for (const raw of [info.thumburl, info.url]) {
      if (typeof raw !== "string") continue;
      const url = raw.split("?")[0];
      if (url.length <= 512 && /^https:\/\/(?:thumb|upload)\.wikimedia\.org\/wikipedia\/commons\/[\w./%~-]+\.(?:jpe?g|png)$/i.test(url)
          && validHttpUrl(url)) {
        images.add(url);
        break;
      }
    }
  }
  return [...images].slice(0, 4);
}

// Extract references only. A separate mediated GET validates the actual file.
export async function imageCandidates(page, validHttpUrl) {
  const urls = await page.locator("img").evaluateAll(images => images.slice(0, 80)
    .map(image => image.currentSrc || image.src)
    .filter(url => url.length <= 512 && /^https:\/\/[^?#]+\.(?:jpe?g|png)$/i.test(url)));
  return [...new Set(urls.filter(url => validHttpUrl(url)))].slice(0, 4);
}
