// Use the cached GitHub badges without loading third-party scripts. Keep both
// links functional when data is unavailable or a badge reports an error.
async function githubBadge(kind) {
  const url = 'https://img.shields.io/github/' + kind + '/MrPeker/blood-on-the-leaves.json';
  try {
    const response = await fetch(url, {
      credentials: 'omit', referrerPolicy: 'no-referrer', signal: AbortSignal.timeout(5000)
    });
    if (!response.ok) return null;
    const badge = await response.json();
    return typeof badge.message === 'string' ? badge.message : null;
  } catch {
    return null;
  }
}

githubBadge('stars').then(stars => {
  if (!stars || !/^(?:\d{1,9}|\d{1,3}(?:,\d{3}){1,2}|\d{1,3}(?:\.\d{1,2})?[kmb])$/i.test(stars)) return;
  const link = document.querySelector('header .github');
  if (!link) return;
  const count = link.querySelector('.star-count');
  const value = /^\d[\d,]*$/.test(stars) ? Number(stars.replaceAll(',', '')) : null;
  count.textContent = value === null ? stars : new Intl.NumberFormat('en', {notation:'compact'}).format(value);
  count.hidden = false;
  link.setAttribute('aria-label', 'Star Blood on the Leaves on GitHub, ' + stars + (value === 1 ? ' star' : ' stars'));
});
githubBadge('v/release').then(tag => {
  if (!tag || !/^v\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(tag)) return;
  const link = document.querySelector('header .release');
  if (!link) return;
  link.querySelector('span').textContent = tag;
  link.setAttribute('aria-label', 'GitHub release ' + tag);
  link.href = 'https://github.com/MrPeker/blood-on-the-leaves/releases/tag/' + tag;
});

function bindCopy(button, text) {
  const name = button.getAttribute("aria-label");
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.classList.add("done");
      button.setAttribute("aria-label", "Copied");
      setTimeout(() => {
        button.classList.remove("done");
        button.setAttribute("aria-label", name);
      }, 1400);
    } catch {
      window.prompt("Copy this command", text);
    }
  });
}
document.querySelectorAll("[data-copy]").forEach(button => bindCopy(button, button.dataset.copy));
document.querySelectorAll("article pre").forEach(block => {
  const lines = document.createElement("span");
  lines.className = "snippet";
  lines.append(...block.childNodes);
  const button = document.createElement("button");
  button.className = "copy";
  button.setAttribute("aria-label", "Copy code");
  bindCopy(button, lines.textContent);
  block.append(lines, button);
});
const tabs = document.querySelectorAll(".tabs button");
tabs.forEach(tab => tab.addEventListener("click", () => {
  tabs.forEach(other => {
    other.setAttribute("aria-pressed", String(other === tab));
    document.getElementById(other.getAttribute("aria-controls")).hidden = other !== tab;
  });
}));

const search = document.querySelector("#search");
if (search) {
  const guides = [...document.querySelectorAll("article")];
  const nav = document.querySelector("aside nav");
  const links = guides.map((guide, i) => {
    const link = document.createElement("a");
    link.href = "#" + guide.id;
    link.textContent = guide.querySelector("h1").textContent;
    nav.append(link);
    if (i) {
      const next = link.cloneNode(true);
      next.textContent = "Next guide · " + link.textContent + " →";
      next.className = "next";
      guides[i-1].append(next);
    }
    return link;
  });
  function showGuide() {
    const index = Math.max(0, guides.findIndex(guide => guide.id === location.hash.slice(1)));
    guides.forEach((guide, i) => {
      guide.hidden = i !== index;
      links[i].classList.toggle("active", i === index);
      links[i].setAttribute("aria-current", i === index ? "page" : "false");
      links[i].hidden = false;
    });
    document.title = links[index].textContent + " · Leaves";
    search.value = "";
    document.querySelector("#empty").hidden = true;
    nav.scrollLeft = links[index].offsetLeft - nav.offsetLeft;
    if (nav.parentElement.scrollHeight > nav.parentElement.clientHeight) {
      nav.parentElement.scrollTop = links[index].offsetTop - nav.parentElement.clientHeight / 2;
    }
    window.scrollTo(0, 0);
  }
  window.addEventListener("hashchange", showGuide);
  search.addEventListener("input", () => {
    const term = search.value.toLowerCase().trim();
    links.forEach((link, i) => {
      link.hidden = !guides[i].textContent.toLowerCase().includes(term);
    });
    document.querySelector("#empty").hidden = links.some(link => !link.hidden);
    nav.scrollLeft = 0;
    nav.parentElement.scrollTop = 0;
  });
  search.addEventListener("keydown", e => {
    if (e.key === "Enter") links.find(link => !link.hidden)?.click();
    if (e.key === "Escape") showGuide();
  });
  nav.addEventListener("click", e => {
    if (e.target.hash === location.hash) showGuide();
  });
  showGuide();
}
