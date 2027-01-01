import { ipcRenderer } from "electron";
ipcRenderer.on("details", (_, data) => {
  for (const key of ["h2", "div", "strong", "p", "samp", "button"]) {
    document.querySelector(key)!.textContent = data[key];
  }
  document.querySelector("img")!.src = data.qr;
  document.querySelector("button")!.onclick = () => window.close();
});
ipcRenderer.on("paired", (_, text) => {
  document.querySelector("strong")!.remove();
  document.querySelector("img")!.remove();
  document.querySelector("p")!.textContent = text;
});
