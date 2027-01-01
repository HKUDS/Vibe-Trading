import "/main.js?v=20261226";
import { projects, snapshot } from "./catalog.js?v=20261226";

const byId = id => document.getElementById(id);
const search = byId("search");
const relation = byId("relation");
const sort = byId("sort");
const categories = byId("categories");
const cards = byId("cards");
const more = byId("more");
const pageSize = 24;
const labels = {
  all: ["All", "全部"], research: ["Research", "投研平台"], backtests: ["Backtests", "量化回测"],
  trading: ["Trading", "交易执行"], data: ["Data", "数据源"], integrations: ["Integrations", "插件与集成"]
};
const language = () => document.documentElement.lang.startsWith("zh") ? 1 : 0;
const choose = (en, zh) => language() ? zh : en;
const label = key => labels[key][language()];
const nameOf = project => project.repo.split("/")[1];
const alphabetical = (a, b) => nameOf(a).localeCompare(nameOf(b), "en") || a.repo.localeCompare(b.repo, "en");
let category = "all";
let limit = pageSize;
let order = [];

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function card(project) {
  const [owner, name] = project.repo.split("/");
  const url = "https://github.com/" + project.repo;
  const article = element("article");
  const title = element("h2");
  const link = element("a", name);
  link.href = url;
  title.append(link);
  const heading = element("div", "", "card-head");
  heading.append(title, element("small", project.license || choose("Unknown license", "许可未知")));
  const author = element("div", "", "author");
  const avatar = element("img");
  avatar.alt = "";
  avatar.loading = "lazy";
  avatar.referrerPolicy = "no-referrer";
  avatar.onerror = () => avatar.remove();
  avatar.src = "https://github.com/" + owner + ".png?size=52";
  author.append(avatar, element("span", owner), element("span", "/" + name));
  const chips = element("div", "", "chips");
  for (const tag of project.tags) chips.append(element("span", tag));
  if (project.archived) chips.append(element("span", choose("Archived", "已归档")));
  const footer = element("div", "", "card-meta");
  const evidence = element("a", relation.querySelector('[value="' + project.relation + '"]').textContent);
  evidence.href = url + (project.commit ? "/commit/" + project.commit : "#readme");
  evidence.title = choose("View source", "查看依据");
  footer.append(element("strong", label(project.category)), evidence, element("span", "☆ " + project.stars));
  article.append(heading, author, element("p", choose(project.en, project.zh)), chips, footer);
  return article;
}

for (const key of Object.keys(labels)) {
  const button = element("button");
  button.onclick = () => { category = key; render(); };
  button.dataset.key = key;
  categories.append(button);
}

function shuffle() {
  order = [...projects];
  for (let i = order.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [order[i], order[j]] = [order[j], order[i]];
  }
}

function render(resetLimit = true) {
  if (resetLimit) limit = pageSize;
  const terms = search.value.trim().toLowerCase().split(/\s+/);
  const candidates = sort.value === "random" ? order : projects;
  const matches = candidates.filter(p => {
    if (relation.value && p.relation !== relation.value) return false;
    const text = [p.repo, p.en, p.zh, p.license, ...labels[p.category], ...p.tags].join(" ").toLowerCase();
    return terms.every(term => text.includes(term));
  });
  const inCategory = (p, key) => key === "all" || p.category === key;
  for (const button of categories.children) {
    const key = button.dataset.key;
    const count = matches.filter(p => inCategory(p, key)).length;
    button.replaceChildren(label(key), element("span", String(count)));
    button.setAttribute("aria-pressed", String(category === key));
  }
  const results = matches.filter(p => inCategory(p, category));
  if (sort.value === "stars") results.sort((a, b) => b.stars - a.stars || alphabetical(a, b));
  if (sort.value === "name") results.sort(alphabetical);
  const visible = results.slice(0, limit);
  cards.replaceChildren(...visible.map(card));
  const progress = visible.length + " / " + results.length;
  byId("status").textContent = results.length ? choose(progress + " projects", "已显示 " + progress + " 个项目") : choose("No matching projects.", "没有匹配的项目。");
  more.hidden = limit >= results.length;
  byId("reset").hidden = results.length !== 0;
}

search.oninput = relation.onchange = () => render();
sort.onchange = () => {
  if (sort.value === "random") shuffle();
  render();
};
byId("shuffle").onclick = () => { sort.value = "random"; sort.onchange(); };
more.onclick = () => {
  const first = limit;
  limit += pageSize;
  render(false);
  cards.children[first]?.querySelector("a").focus({ preventScroll: true });
};
byId("reset").onclick = () => {
  search.value = relation.value = "";
  category = "all";
  render();
  search.focus();
};
document.querySelector(".directory time").textContent = snapshot;
new MutationObserver(() => render(false)).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
sort.onchange();
