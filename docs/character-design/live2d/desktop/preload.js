// 桌宠窗口与主进程之间的桥接：转发拖拽、滚轮缩放、点击穿透、全局鼠标、右键像素菜单及其状态同步。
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
  updateMenu(items) {
    ipcRenderer.send('pet:menu-update', items);
  },
  zoom(steps) {
    ipcRenderer.send('pet:zoom', steps);
  },
});

contextBridge.exposeInMainWorld('petMenu', {
  ready() {
    ipcRenderer.send('pet:menu-ready');
  },
  act(action) {
    ipcRenderer.send('pet:menu-action', action);
  },
  resize(width, height) {
    ipcRenderer.send('pet:menu-resize', width, height);
  },
  close() {
    ipcRenderer.send('pet:menu-close');
  },
});

ipcRenderer.on('pet:command', (_event, id) => {
  window.postMessage({ type: 'pet-command', id }, '*');
});

ipcRenderer.on('pet:cursor', (_event, point) => {
  window.postMessage({ type: 'pet-cursor', x: point.x, y: point.y }, '*');
});

ipcRenderer.on('pet:menu-state', (_event, payload) => {
  window.postMessage({ type: 'pet-menu-state', payload }, '*');
});
