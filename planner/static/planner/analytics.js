// Runs before Vercel's visit counter and trims what it sends: places typed into the search
// form sit after the "?", and a saved trip's address is its private link.
window.va = window.va || function () { (window.vaq = window.vaq || []).push(arguments); };
window.va("beforeSend", (event) => {
  const url = new URL(event.url);
  url.search = "";
  url.hash = "";
  url.pathname = url.pathname.replace(/^\/trips\/[^/]+/, "/trips/saved");
  return { ...event, url: url.href };
});
