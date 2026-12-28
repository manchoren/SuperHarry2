// Extract references only. A separate mediated GET validates the actual file.
export async function imageCandidates(page, validHttpUrl) {
  const urls = await page.locator("img").evaluateAll(images => images.slice(0, 80)
    .map(image => image.currentSrc || image.src)
    .filter(url => url.length <= 512 && /^https:\/\/[^?#]+\.(?:jpe?g|png)$/i.test(url)));
  return [...new Set(urls.filter(url => validHttpUrl(url)))].slice(0, 4);
}
