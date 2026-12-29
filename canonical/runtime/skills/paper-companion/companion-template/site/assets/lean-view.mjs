// SPDX-License-Identifier: Apache-2.0
// The /lean/ page of a paper's companion website: the paper's pages drawn with pdf.js, one region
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
// A passage can share its printed text with several declarations. On the
// paper the smallest whole passage wins, with the main theorem first on ties.
const area = new Map(data.marks.map(m => [m, m.regions.reduce((a, r) =>
  a + r.rects.reduce((b, [, , w, h]) => b + w * h, 0), 0)]));
const order = [...data.marks].sort((a, b) => area.get(a) - area.get(b)
  || Number(data.main.includes(b.name)) - Number(data.main.includes(a.name)) || a.number - b.number);
const regions = new Map();
let pinned = null;
let preview = null;
let anchor = null;
let pdf = null;

document.documentElement.classList.add('js');
viewer.hidden = false;
for (const [mark, card] of cards) card.id = `card-m${mark}`;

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
  label.textContent = `Page ${index + 1} · `;
  const copy = document.createElement('button');
  copy.type = 'button';
  copy.textContent = 'Select text';
  copy.setAttribute('aria-pressed', 'false');
  copy.addEventListener('click', () => toggleText(pages[index], copy).catch(showError));
  label.append(copy);
  const list = document.createElement('ol');
  list.className = 'page-cards';
  list.setAttribute('aria-label', `Lean declarations on page ${index + 1}`);
  const group = document.createElement('li');
  group.className = 'page-group';
  rail.append(group);
  pagesBox.append(box, label);
  return { box, canvas, label, list, group, width, height, index, links: [] };
});

for (const mark of data.marks) {
  const links = [];
  regions.set(mark.number, links);
  for (const region of mark.regions) {
    const page = pages[region.page - 1];
    for (const [x, y, w, h] of region.rects) {
      const link = document.createElement('a');
      link.className = 'region';
      link.href = `#m${mark.number}`;
      link.dataset.mark = String(mark.number);
      link.setAttribute('aria-label', `Passage ${mark.number}, ${mark.name}, page ${region.page}`);
      link.style.left = `${100 * x / page.width}%`;
      link.style.top = `${100 * (page.height - y - h) / page.height}%`;
      link.style.width = `${100 * w / page.width}%`;
      link.style.height = `${100 * h / page.height}%`;
      link.style.setProperty('--priority', order.length - order.indexOf(mark));
      if (!links.length) link.id = `m${mark.number}`;
      else link.tabIndex = -1;
      page.box.append(link);
      page.links.push(link);
      links.push(link);
    }
  }
  const first = mark.regions[0];
  (first ? pages[first.page - 1].list : rail).append(cards.get(mark.number));
}

function showError(error) {
  status.textContent = `The pages could not be drawn (${error.message}). The cards still list every passage. The PDF link opens the paper.`;
}

// Render only nearby pages. Serialize redraws on each canvas so that resizing
// during a render cannot leave an older bitmap stretched across a wider page.
async function draw(page) {
  if (!pdf || !page.near || page.drawing) return;
  const pixels = () => Math.round(page.box.clientWidth * window.devicePixelRatio);
  if (page.rendered === pixels()) return;
  page.drawing = true;
  try {
    page.pdfPage ??= await pdf.getPage(page.index + 1);
    while (page.near && page.rendered !== pixels()) {
      const width = pixels();
      const viewport = page.pdfPage.getViewport({ scale: width / page.width });
      delete page.box.dataset.drawn;
      page.canvas.width = width;
      page.canvas.height = Math.round(viewport.height);
      await page.pdfPage.render({ canvas: page.canvas, viewport }).promise;
      page.rendered = width;
      page.box.dataset.drawn = 'true';
    }
  } finally {
    page.drawing = false;
  }
}

async function toggleText(page, button) {
  if (!pdf) return;
  const enabled = page.box.classList.toggle('selecting');
  button.setAttribute('aria-pressed', String(enabled));
  button.textContent = enabled ? 'Show Lean links' : 'Select text';
  if (!enabled || page.text) return;
  const container = document.createElement('div');
  container.className = 'textLayer';
  page.box.append(container);
  page.text = container;
  page.pdfPage ??= await pdf.getPage(page.index + 1);
  const viewport = page.pdfPage.getViewport({ scale: page.box.clientWidth / page.width });
  container.style.setProperty('--total-scale-factor', viewport.scale);
  await new pdfjs.TextLayer({ textContentSource: page.pdfPage.streamTextContent(), container, viewport }).render();
}

const observer = new IntersectionObserver(entries => {
  for (const entry of entries) {
    const page = pages[Number(entry.target.dataset.page) - 1];
    page.near = entry.isIntersecting;
    draw(page).catch(showError);
  }
}, { rootMargin: '800px 0px' });

// Each printed page owns its list. When it cannot fit, that list scrolls
// independently instead of displacing every subsequent page's declarations.
function layout() {
  if (preview) hover(null);
  for (const page of pages) {
    if (narrow.matches) {
      if (page.list.parentElement !== pagesBox) page.label.after(page.list);
    } else if (page.list.parentElement !== page.group) {
      page.group.append(page.list);
    }
    page.text?.style.setProperty('--total-scale-factor', page.box.clientWidth / page.width);
    draw(page).catch(showError);
  }
  if (!narrow.matches) {
    const bounds = rail.getBoundingClientRect();
    viewer.style.setProperty('--rail-left', `${bounds.left}px`);
    viewer.style.setProperty('--rail-width', `${bounds.width}px`);
    for (const page of pages) {
      page.group.style.top = `${page.box.offsetTop}px`;
      page.group.style.height = `${page.box.offsetHeight}px`;
      const items = [...page.list.children];
      const heights = items.map(card => card.querySelector('.card-head').offsetHeight + 8);
      let space = Math.max(0, page.box.clientHeight - heights.reduce((a, b) => a + b, 0));
      let bottom = 0;
      items.forEach((card, i) => {
        const target = regions.get(Number(card.dataset.mark))[0].offsetTop;
        const gap = Math.min(space, Math.max(0, target - bottom));
        card.style.setProperty('--row', `${bottom + gap}px`);
        space -= gap;
        bottom += gap + heights[i];
      });
    }
  }
  if (pinned) placePanel(pinned, anchor);
}

function placePanel(mark, link, scroll = false) {
  const card = cards.get(mark);
  if (scroll) {
    const r = link.getBoundingClientRect();
    const target = narrow.matches ? (innerHeight - card.offsetHeight) / 2 : innerHeight / 2;
    window.scrollBy(0, r.top + r.height / 2 - target);
  }
  if (!narrow.matches) {
    const y = link?.getBoundingClientRect().top ?? 0;
    card.style.setProperty('--panel-top', `${Math.max(8, Math.min(y, innerHeight - card.offsetHeight - 8))}px`);
  }
}

// Include outer passages as well as declarations with exactly the same bounds.
function choices(link, point) {
  const r = link.getBoundingClientRect();
  const [x, y] = point ?? [r.left + r.width / 2, r.top + r.height / 2];
  const hits = new Set([Number(link.dataset.mark)]);
  for (const other of pages[Number(link.parentElement.dataset.page) - 1].links) {
    const b = other.getBoundingClientRect();
    if (x >= b.left && x < b.right && y >= b.top && y < b.bottom) hits.add(Number(other.dataset.mark));
  }
  return order.filter(m => hits.has(m.number));
}

function highlight(mark, on) {
  for (const link of regions.get(mark) ?? []) link.classList.toggle('active', on);
  cards.get(mark)?.classList.toggle('active', on);
}

function hover(mark, link) {
  if (pinned || narrow.matches) return;
  if (preview) {
    highlight(preview, false);
    cards.get(preview).classList.remove('preview');
  }
  preview = mark;
  if (!mark) return;
  highlight(mark, true);
  if (link) {
    cards.get(mark).classList.add('preview');
    placePanel(mark, link);
  }
}

function closeCard() {
  if (!pinned) return;
  const card = cards.get(pinned);
  card.classList.remove('pinned');
  const toggle = card.querySelector('.card-toggle');
  toggle.setAttribute('aria-expanded', 'false');
  toggle.textContent = 'Details';
  card.querySelector('.choices')?.remove();
  highlight(pinned, false);
  pinned = null;
}

function changeURL(mark) {
  const hash = mark ? `#m${mark}` : '';
  if (location.hash !== hash) history.pushState(null, '', location.pathname + location.search + hash);
}

function pin(mark, link = regions.get(mark)?.[0], scroll = true, options) {
  closeCard();
  hover(null);
  if (!mark) return;
  const page = link.parentElement;
  if (page.classList.contains('selecting')) page.nextElementSibling.querySelector('button').click();
  pinned = mark;
  anchor = link;
  const card = cards.get(mark);
  const toggle = card.querySelector('.card-toggle');
  toggle.setAttribute('aria-expanded', 'true');
  toggle.textContent = 'Close';
  card.classList.add('pinned');
  highlight(mark, true);
  options ??= choices(link);
  if (options.length > 1) {
    const label = document.createElement('label');
    label.className = 'choices';
    label.textContent = `${options.length} declarations here`;
    const select = document.createElement('select');
    for (const m of options) select.add(new Option(m.name, m.number, false, m.number === mark));
    select.addEventListener('change', () => {
      const next = Number(select.value);
      choose(next, link, false, options);
      cards.get(next).querySelector('select')?.focus({ preventScroll: true });
    });
    label.append(select);
    card.querySelector('.card-head').after(label);
  }
  card.scrollTop = 0;
  placePanel(mark, link, scroll || narrow.matches);
}

function choose(mark, link, scroll, options) {
  changeURL(mark);
  pin(mark, link, scroll, options);
}

// Tabbing to a region scrolls the page. Cards crossing a stationary pointer
// must not clear the preview of the link that still has keyboard focus.
function mousePreview(mark, link) {
  if (!document.activeElement?.matches('.region:focus-visible')) hover(mark, link);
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
  toggle.addEventListener('click', () => choose(pinned === mark ? null : mark));
  head.addEventListener('click', event => {
    if (!event.target.closest('a, button')) choose(mark);
  });
  card.addEventListener('mouseenter', () => mousePreview(mark));
  card.addEventListener('mouseleave', () => mousePreview(null));
  for (const link of regions.get(mark)) {
    link.addEventListener('mouseenter', () => mousePreview(mark, link));
    link.addEventListener('mouseleave', () => mousePreview(null));
    link.addEventListener('focus', () => hover(mark, link));
    link.addEventListener('blur', () => hover(null));
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.shiftKey || event.altKey || event.metaKey) return;
      event.preventDefault();
      const point = event.detail ? [event.clientX, event.clientY] : null;
      choose(mark, link, false, choices(link, point));
      if (event.detail === 0) toggle.focus({ preventScroll: true });
    });
  }
}

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape' || !pinned) return;
  choose(null);
  anchor.focus({ preventScroll: true });
  hover(null);
});

function followHash() {
  const match = /^#m(\d+)$/.exec(location.hash);
  const mark = match && Number(match[1]);
  pin(cards.has(mark) ? mark : null);
  const page = /^#p(\d+)$/.exec(location.hash);
  if (page && pages[Number(page[1]) - 1]) pages[Number(page[1]) - 1].box.scrollIntoView({ block: 'start' });
}

layout();
new ResizeObserver(layout).observe(pagesBox);
window.addEventListener('resize', () => {
  layout();
  if (pinned) placePanel(pinned, anchor, true);
});
window.addEventListener('hashchange', followHash);
followHash();
pages.forEach(page => observer.observe(page.box));
try {
  pdf = await pdfjs.getDocument({ url: data.pdf }).promise;
  status.textContent = '';
  for (const page of pages) draw(page).catch(showError);
} catch (error) {
  showError(error);
}
