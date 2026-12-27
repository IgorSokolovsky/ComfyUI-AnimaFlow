// The list of films, on the start screen and in its own window.
import { api } from "./api.mjs";
import { ask, button, dialog, el, notice } from "./dom.mjs";
import { TYPES, lengthName } from "./film.mjs";
import { tokenFor } from "./lock.mjs";

// does: {open(id), removed(), removing(id)} where removing lets go of a film before it is deleted.
function filmRow(project, does) {
  const name = project.title || "Film without a title";
  const remove = button("Delete", async () => {
    if (!await ask("Delete \"" + name + "\"? It moves to the trash folder inside Story Studio's data folder.", "Delete film")) return;
    remove.disabled = true;
    try {
      await does.removing?.(project.id);
      await api("DELETE", "api/projects/" + project.id, { token: tokenFor(project.id) });
      await does.removed();
    } catch (error) {
      remove.disabled = false;
      notice(error.message);
    }
  }, "bare small", { attrs: { "aria-label": "Delete " + name } });
  if (project.problem) return el("li", { className: "film" }, el("p", { className: "look", textContent: project.problem }), remove);
  const kind = (TYPES.find(([id]) => id === project.type) || TYPES[0])[1];
  return el("li", { className: "film" }, el("button", { type: "button", className: "thing", on: { click: () => does.open(project.id) } }, el("span", {}, el("b", { textContent: name }),
    el("small", { className: "soft", textContent: kind[0].toUpperCase() + kind.slice(1) + ", " + lengthName(project.minutes) + (project.scenes ? "" : ", not written yet") }),
    el("small", { className: "soft", textContent: "Saved " + new Date(project.updated * 1000).toLocaleString() }))), remove);
}

export const filmList = (projects, does) => projects.length ? el("ul", { className: "films" }, projects.map((project) => filmRow(project, does)))
  : el("p", { className: "soft", textContent: "None yet. Your first one starts with an idea." });

export function openFilms({ open, create, removing }) {
  const place = el("div", {}, el("p", { className: "soft", textContent: "Loading your films…" }));
  const box = dialog("Your films", place, el("div", { className: "row" }, button("New film", () => { box.close(); create(); })));
  box.classList.add("large");
  const fill = async () => {
    try {
      const { projects } = await api("GET", "api/projects");
      place.replaceChildren(filmList(projects, { open: (id) => { box.close(); open(id); }, removing, removed: fill }));
    } catch (error) {
      place.replaceChildren(el("p", { className: "look", textContent: error.message }));
    }
  };
  fill();
}
