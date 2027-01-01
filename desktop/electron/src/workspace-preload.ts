import { ipcRenderer } from "electron";

window.addEventListener("DOMContentLoaded", () => {
  const params = new URLSearchParams(location.search);
  document.documentElement.lang = params.get("lang")!;
  document.documentElement.dir = params.get("dir")!;
  document.querySelector("label")!.textContent = params.get("title");
  document.querySelector("#hint")!.textContent = params.get("hint");
  document.querySelector("button")!.textContent = params.get("connect");
  const address = document.querySelector("input")!;
  document.querySelector("form")!.addEventListener("submit", event => {
    event.preventDefault();
    ipcRenderer.send("workspace:open", address.value);
  });
  ipcRenderer.on("workspace:invalid", () => {
    document.querySelector("#error")!.textContent = params.get("invalid");
    address.focus();
  });
});
