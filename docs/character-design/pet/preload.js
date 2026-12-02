// Bridge between the viewer page and the pet window: dragging, Ctrl+wheel zoom, click-through, the
// global cursor and the right-click menu (the page lists the entries and runs the chosen one).  It
// keeps no state of its own: it starts afresh with every page, and the window's state is main.js's.
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('petShell', {
  drag(dx, dy) {
    ipcRenderer.send('pet:drag', dx, dy);
  },
  setClickThrough(through) {
    ipcRenderer.send('pet:click-through', through);
  },
  showMenu(items) {
    ipcRenderer.send('pet:menu', items);
  },
  zoom(steps) {
    ipcRenderer.send('pet:zoom', steps);
  },
});

ipcRenderer.on('pet:command', (_event, id) => {
  window.postMessage({ type: 'pet-command', id }, '*');
});

ipcRenderer.on('pet:cursor', (_event, point) => {
  window.postMessage({ type: 'pet-cursor', x: point.x, y: point.y }, '*');
});
