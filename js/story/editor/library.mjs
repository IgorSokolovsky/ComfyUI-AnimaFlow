// My characters as data and as cards to choose from. The window itself is in studio.js.
import { api } from "./api.mjs";
import { dialog, el, image } from "./dom.mjs";
import { isAdult, pictureUrl } from "./film.mjs";

export const listCharacters = async () => (await api("GET", "api/characters")).characters;
export const shared = ({ name, age, look, voice, minor }) => ({ name, age, look, voice, minor: Boolean(minor) });
export const underage = (person) => Boolean(person.minor) || !isAdult(person.age);
export const personUrl = (id) => "api/characters/" + id;

// Copies a picture of someone in My characters into the open film and returns its new id.
export async function copyIn(url, token, person, picture, more = {}) {
  return (await api("POST", url + "/pictures", { token, owner: "characters", id: person, picture, ...more })).id;
}

// refuse(person) returns why someone cannot be chosen, or "".
export function cards(people, choose, refuse = () => "") {
  if (!people.length) return el("p", { className: "soft", textContent: "Nobody here yet." });
  return el("ul", { className: "people" }, people.map((person) => {
    const problem = person.problem || refuse(person);
    return el("li", {}, el("button", { type: "button", className: "person-card", disabled: Boolean(problem), on: { click: () => choose(person) } },
      person.picture ? image(pictureUrl(personUrl(person.id), person.picture)) : null,
      el("b", { textContent: person.problem ? "Damaged file" : person.name + (person.age.trim() ? ", " + person.age : "") }),
      el("small", { className: problem ? "look" : "soft", textContent: problem || person.look })));
  }));
}

// Whose face should this character of the film have? use(person) copies it.
export async function chooseFace(row, use) {
  const place = el("div", {}, el("p", { className: "soft", textContent: "Loading…" }));
  const said = el("p", { className: "look", attrs: { role: "status" } });
  const box = dialog("Choose a face for " + (row.name || "this character"), el("p", { className: "soft", textContent: "The face stays recognisable. Age, hair and clothes follow the description in this film." }), place, said);
  box.classList.add("large");
  // Rule 1. The server refuses it as well.
  const refuse = (person) => !person.picture ? "No portrait yet." : underage(person) && !underage(row) ? "Counts as under 18, so not for an adult character." : "";
  let busy = false;
  try {
    place.replaceChildren(cards(await listCharacters(), async (person) => {
      if (busy) return;
      busy = true;
      said.textContent = "";
      try {
        await use(person);
        box.close();
      } catch (error) {
        said.textContent = error.message;
      } finally {
        busy = false;
      }
    }, refuse));
  } catch (error) {
    place.replaceChildren();
    said.textContent = error.message;
  }
}
