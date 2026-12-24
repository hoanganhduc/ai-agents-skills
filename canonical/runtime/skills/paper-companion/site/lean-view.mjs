// SPDX-License-Identifier: Apache-2.0
// The /lean/ page of a paper-companion site: the paper's pages drawn with pdf.js, one region
// per marked passage, and the passage's card beside it. The paper column with a rail of cards
// follows the paper view of the Lax archive (https://laxarchive.org), restated from its
// specification; no code of Lax is used. Without JavaScript the page keeps its static list of
// cards, each with its page number and a link into the PDF.
import * as pdfjs from './pdfjs/pdf.min.mjs';

pdfjs.GlobalWorkerOptions.workerSrc = new URL('./pdfjs/pdf.worker.min.mjs', import.meta.url).href;

const data = JSON.parse(document.getElementById('companion-data').textContent);
const viewer = document.getElementById('viewer');
const pagesBox = document.getElementById('pages');
const rail = document.getElementById('rail');
const status = document.getElementById('viewer-status');
const cards = new Map([...document.querySelectorAll('#cards > .card')].map((c) => [Number(c.dataset.mark), c]));
// 900 pixels: the breakpoint the specification of the Lax paper view records.
const narrow = window.matchMedia('(max-width: 900px)');
const GAP = 8; // pixels between cards in the rail; agent-chosen
const AHEAD = 800; // pages this many pixels above or below the screen are drawn early; agent-chosen

document.documentElement.classList.add('js');
viewer.hidden = false;
// With the viewer, a passage link #m<n> lands on the passage: the first region takes the id
// and the card gives it up.
for (const [mark, card] of cards) card.id = `card-m${mark}`;

// One box per page with the page's aspect ratio, so regions can be placed before drawing.
const pages = data.pages.map(([width, height], index) => {
  const box = document.createElement('div');
  box.className = 'page';
  box.dataset.page = String(index + 1);
  box.style.aspectRatio = `${width} / ${height}`;
  const canvas = document.createElement('canvas');
  canvas.setAttribute('aria-hidden', 'true');
  box.append(canvas);
  const label = document.createElement('p');
  label.className = 'page-label';
  label.textContent = `Page ${index + 1}`;
  const list = document.createElement('ol');
  list.className = 'page-cards';
  pagesBox.append(box, label, list);
  return { box, canvas, list, width, height, drawn: false };
});

// Regions are links to their passage, in percent of the page, so they scale with it.
// Smaller regions sit on top, so a click inside nested passages picks the innermost one.
const regions = new Map();
for (const mark of data.marks) {
  regions.set(mark.number, []);
  for (const region of mark.regions) {
    const page = pages[region.page - 1];
    for (const [x, y, w, h] of region.rects) {
      const link = document.createElement('a');
      link.className = 'region';
      link.href = `#m${mark.number}`;
      link.dataset.mark = String(mark.number);
      link.setAttribute('aria-label', `Passage ${mark.number}, ${mark.name}, page ${region.page}`);
      link.style.left = `${(100 * x) / page.width}%`;
      link.style.top = `${(100 * (page.height - y - h)) / page.height}%`;
      link.style.width = `${(100 * w) / page.width}%`;
      link.style.height = `${(100 * h) / page.height}%`;
      link.style.zIndex = String(10 + Math.max(0, 1000 - Math.round((w * h) / 100)));
      if (!regions.get(mark.number).length) link.id = `m${mark.number}`;
      page.box.append(link);
      regions.get(mark.number).push(link);
    }
  }
}

let pdf = null;
const drawing = new Map();
async function draw(index) {
  const page = pages[index];
  if (page.drawn || !pdf) return;
  page.drawn = true;
  const pdfPage = await pdf.getPage(index + 1);
  const scale = (page.box.clientWidth / page.width) * (window.devicePixelRatio || 1);
  const viewport = pdfPage.getViewport({ scale });
  page.canvas.width = Math.floor(viewport.width);
  page.canvas.height = Math.floor(viewport.height);
  await pdfPage.render({ canvas: page.canvas, viewport }).promise;
  page.box.dataset.drawn = 'true';
}
const observer = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (entry.isIntersecting) {
      const index = Number(entry.target.dataset.page) - 1;
      if (!drawing.has(index)) drawing.set(index, draw(index).catch(showError));
    }
  }
}, { rootMargin: `${AHEAD}px 0px` });

function showError(error) {
  status.textContent = `The pages could not be drawn (${error.message}). The cards below still list every passage; the PDF link opens the paper.`;
}

// The first region of a mark, in pixels from the top of the viewer.
function regionTop(mark) {
  const first = regions.get(mark)?.[0];
  if (!first) return null;
  return first.parentElement.offsetTop + first.offsetTop;
}

function layout() {
  const order = [...cards.keys()].sort((a, b) => (regionTop(a) ?? Infinity) - (regionTop(b) ?? Infinity) || a - b);
  if (narrow.matches) {
    rail.style.height = '';
    for (const mark of order) {
      const card = cards.get(mark);
      card.style.top = '';
      const first = data.marks.find((m) => m.number === mark)?.regions[0];
      (first ? pages[first.page - 1].list : rail).append(card);
    }
    return;
  }
  let bottom = 0;
  for (const mark of order) {
    const card = cards.get(mark);
    rail.append(card);
    const top = Math.max(regionTop(mark) ?? bottom, bottom);
    card.style.top = `${top}px`;
    bottom = top + card.querySelector('.card-head').offsetHeight + GAP;
  }
  rail.style.height = `${Math.max(bottom, pagesBox.offsetHeight)}px`;
}

function setActive(mark, on) {
  cards.get(mark)?.classList.toggle('active', on);
  for (const link of regions.get(mark) ?? []) link.classList.toggle('active', on);
}

function pin(mark, { scroll = false } = {}) {
  for (const [other, card] of cards) {
    const open = other === mark ? !card.classList.contains('pinned') || scroll : false;
    card.classList.toggle('pinned', open);
    card.querySelector('.card-toggle')?.setAttribute('aria-expanded', String(open));
  }
  if (scroll) regions.get(mark)?.[0]?.scrollIntoView({ block: 'center' });
  for (const link of regions.get(mark) ?? []) {
    link.classList.remove('flash');
    void link.offsetWidth; // restart the animation
    link.classList.add('flash');
  }
}

for (const [mark, card] of cards) {
  const head = card.querySelector('.card-head');
  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.className = 'card-toggle';
  toggle.setAttribute('aria-expanded', 'false');
  toggle.setAttribute('aria-controls', `m${mark}-body`);
  toggle.textContent = 'Details';
  head.append(toggle);
  toggle.addEventListener('click', () => pin(mark));
  head.addEventListener('click', (event) => {
    if (event.target.closest('a, button')) return;
    pin(mark, { scroll: true });
  });
  for (const element of [card, ...(regions.get(mark) ?? [])]) {
    element.addEventListener('mouseenter', () => setActive(mark, true));
    element.addEventListener('mouseleave', () => setActive(mark, false));
    element.addEventListener('focus', () => setActive(mark, true));
    element.addEventListener('blur', () => setActive(mark, false));
  }
}

function followHash() {
  const match = /^#m(\d+)$/.exec(window.location.hash);
  if (match && cards.has(Number(match[1]))) pin(Number(match[1]), { scroll: true });
  // #p<n> opens a printed page, for links from the visual view to results without a marked passage.
  const page = /^#p(\d+)$/.exec(window.location.hash);
  if (page && pages[Number(page[1]) - 1]) pages[Number(page[1]) - 1].box.scrollIntoView({ block: 'start' });
}

layout();
new ResizeObserver(() => layout()).observe(pagesBox);
narrow.addEventListener('change', layout);
window.addEventListener('hashchange', followHash);
followHash();
pages.forEach((page) => observer.observe(page.box));
try {
  pdf = await pdfjs.getDocument({ url: data.pdf }).promise;
  status.textContent = '';
  for (const [index, task] of drawing) if (!pages[index].drawn) drawing.set(index, draw(index).catch(showError));
  for (const page of pages) {
    const rect = page.box.getBoundingClientRect();
    if (rect.bottom > -AHEAD && rect.top < window.innerHeight + AHEAD) draw(pages.indexOf(page)).catch(showError);
  }
} catch (error) {
  showError(error);
}
