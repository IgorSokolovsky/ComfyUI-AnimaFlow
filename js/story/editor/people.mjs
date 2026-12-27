// The people of the open film: adding someone, and the way to and from My characters.
import { api } from "./api.mjs";
import { blockedText } from "./blocked.mjs";
import { button, dialog, el, field } from "./dom.mjs";
import { basis, byId, isStale, newId } from "./film.mjs";
import { cards, copyIn, listCharacters, shared, underage } from "./library.mjs";
import { S, draw, edit, filmToken, filmUrl } from "./store.mjs";
import { failure, runStep } from "./writer.mjs";

// A film gets its own copy. Someone under 18 here stays under 18 in every film.
// The library portrait and sheet are copied too: the film's own picture is made from the portrait,
// and both are used as they are when the original look is kept.
export async function filmCopy(person) {
  const copy = { id: newId(), ...shared(person), minor: underage(person), source: person.id, pictures: [], picture: "", sheet: "", prompts: {} };
  const bring = async (picture, kind, basis) => picture ? [{ id: await copyIn(filmUrl(), filmToken(), person.id, picture), kind, prompt: "", basis }] : [];
  copy.pictures = (await Promise.all([bring(person.picture, "origin", ""), bring(person.picture && person.sheet, "sheet", "origin")])).flat();
  return copy;
}

// A form that asks the writer for one person. film is null for My characters.
export function describe(film, label, done) {
  const wish = el("textarea", { maxLength: 4000, placeholder: "A retired boxer, 58, kind eyes, broken nose" });
  const state = el("div", { className: "said", attrs: { role: "status" } });
  const send = el("button", { className: "btn go", textContent: label });
  const form = el("form", { className: "stack" }, field("Describe the person", wish),
    el("p", { className: "soft small", textContent: "The writer fills in the name, age, look and voice. You can change all of it." }), el("div", { className: "row" }, send,
      button("Fill it in myself", () => done({ name: "", age: "", look: "", voice: "", minor: false }), "bare")), state);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!wish.value.trim()) return wish.focus();
    send.disabled = true;
    state.replaceChildren(el("span", { className: "soft", textContent: "Creating the character…" }));
    try {
      const result = await runStep("person", film, { request: wish.value });
      if (!form.isConnected) return;
      if (result.blocked) state.replaceChildren(blockedText(result.blocked));
      else await done(result.person);
    } catch (error) {
      state.replaceChildren(el("p", { className: "look", textContent: failure(error).text }));
    } finally {
      send.disabled = false;
    }
  });
  return form;
}

// Adds someone to the open film: from My characters, or new and only for this film.
export async function addCharacter(added) {
  const film = S.id;
  const add = (person) => {
    if (S.id !== film) return;
    edit((open) => open.characters.push(person));
    box.close();
    added(person.id);
  };
  const place = el("div", {}, el("p", { className: "soft", textContent: "Loading…" }));
  const box = dialog("Add a character", el("div", { className: "stack" }, el("h3", { textContent: "From My characters" }), place,
    el("h3", { textContent: "Or someone new, only for this film" }), describe(S.film, "Create", (person) => add({ id: newId(), ...shared(person), source: "" }))));
  box.classList.add("large");
  try {
    const people = await listCharacters();
    place.replaceChildren(cards(people.filter((person) => !S.film.characters.some((own) => own.source === person.id)), async (person) => {
      try {
        const copy = await filmCopy(person);
        if (box.isConnected) add(copy);
      } catch (error) {
        place.append(el("p", { className: "look", textContent: error.message }));
      }
    }));
  } catch (error) {
    place.replaceChildren(el("p", { className: "look", textContent: error.message }));
  }
}

export async function saveToLibrary(id) {
  const film = S.id;
  try {
    const own = byId(S.film.characters, id);
    let person = await api("POST", "api/characters", { character: shared(own) });
    if (own.picture) {
      const url = "api/characters/" + person.id;
      const next = { ...shared(person), pictures: [], picture: "", sheet: "" };
      // The library has no film style, so a picture that still fits is marked anew.
      const bring = async (name, kind) => {
        const used = own.pictures.find((picture) => picture.id === own[name]);
        const id = (await api("POST", url + "/pictures", { owner: "projects", id: film, picture: used.id })).id;
        next.pictures.push({ id, kind, prompt: used.prompt, basis: isStale(S.film, own, name, used) ? used.basis : basis(null, next, name) });
        next[name] = id;
      };
      await bring("picture", "main");
      if (own.sheet) await bring("sheet", "sheet");
      person = await api("PUT", url, { revision: person.revision, character: next });
    }
    if (S.id !== film) return;
    edit((open) => { const own = byId(open.characters, id); if (own) own.source = person.id; });
    S.said = { text: person.name + " is now in My characters and can be used in other films." };
  } catch (error) {
    S.said = { text: error.message, bad: true };
  }
  draw();
}
