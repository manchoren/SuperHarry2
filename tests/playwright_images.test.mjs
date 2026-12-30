import test from "node:test";
import assert from "node:assert/strict";
import { commonsImages, isCommonsSearch } from "../superharry/skills/playwright/images.mjs";

const base = "https://upload.wikimedia.org/wikipedia/commons/";
const page = (index, name, mime = "image/jpeg") => ({
  index, imageinfo: [{ mime, url: base + name + "?utm_source=commons" }],
});

test("Commons search is limited to the file namespace on the expected host", () => {
  const url = "https://commons.wikimedia.org/w/api.php?generator=search&gsrnamespace=6";
  assert.equal(isCommonsSearch(url), true);
  assert.equal(isCommonsSearch(url.replace("=6", "=0")), false);
  assert.equal(isCommonsSearch(url.replace("commons.", "other.")), false);
});

test("return four distinct ranked image references accepted by the browser", () => {
  const pages = [page(6, "f.jpg"), page(2, "b.png", "image/png"), page(1, "a.jpg"),
    page(3, "a.jpg"), page(0, "blocked.jpg"), page(0, "animation.jpg", "image/gif"),
    page(4, "d.jpg"), page(5, "e.jpg"), page(7, "g.jpg")];
  pages[2].imageinfo[0].thumburl = "https://other.example/untrusted.jpg";
  pages[1].imageinfo[0].thumburl = base + "thumb/b.png?utm_source=commons";
  const result = commonsImages(JSON.stringify({ query: { pages } }), url => !url.includes("blocked"));
  assert.deepEqual(result, ["a.jpg", "thumb/b.png", "d.jpg", "e.jpg"].map(name => base + name));
});

test("distinguish provider errors from empty searches", () => {
  assert.throws(() => commonsImages('{"error":{"code":"busy"}}', () => true));
  assert.deepEqual(commonsImages('{"batchcomplete":true}', () => true), []);
});
