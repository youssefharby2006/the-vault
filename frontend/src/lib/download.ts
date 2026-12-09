/**
 * Handing a file to the browser.
 *
 * The one piece of this that has to touch the DOM. Kept out of the api modules
 * so they stay pure transport and can be read without wondering what they do to
 * the page.
 *
 * The object URL is revoked on the next frame rather than immediately: revoking
 * it in the same tick cancels the download in some browsers, and never revoking
 * it holds the whole file in memory until the tab closes.
 */
export function saveFile(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");

  link.href = url;
  link.download = filename;
  link.style.display = "none";

  document.body.appendChild(link);
  link.click();
  link.remove();

  requestAnimationFrame(() => {
    URL.revokeObjectURL(url);
  });
}
