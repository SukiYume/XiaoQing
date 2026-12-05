"""Pendo Web 模态框的内容边界、焦点和关闭生命周期。"""

from __future__ import annotations

from typing import Final

from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.paths import REPOSITORY_ROOT

ROOT        : Final = REPOSITORY_ROOT
MODAL_CLIENT: Final = (
    ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "components" / "modal.js"
)

MODAL_SETUP: Final = r"""
    globalThis.__state = { templateHtml: [], errors: [] };
    globalThis.console.error = (...args) => {
        __state.errors.push(args.map((value) => String(value)).join(' '));
    };

    class FakeClassList {
        constructor() { this.values = new Set(); }
        add(...names) { names.forEach((name) => this.values.add(name)); }
        remove(...names) { names.forEach((name) => this.values.delete(name)); }
        contains(name) { return this.values.has(name); }
    }

    class FakeNode {
        constructor() {
            this.parentElement = null;
            this.isConnected = false;
        }
    }

    const connectTree = (node, connected) => {
        node.isConnected = connected;
        for (const child of node.children || []) connectTree(child, connected);
    };

    const parseButtons = (html) => {
        const fragment = { isFragment: true, children: [] };
        const pattern = /<button\b([^>]*)>([\s\S]*?)<\/button>/gi;
        for (const match of html.matchAll(pattern)) {
            const button = new FakeElement('button');
            const attrs = match[1];
            button.id = attrs.match(/\bid="([^"]*)"/)?.[1] || '';
            button.className = attrs.match(/\bclass="([^"]*)"/)?.[1] || '';
            button.type = attrs.match(/\btype="([^"]*)"/)?.[1] || '';
            button.textContent = match[2].replace(/<[^>]*>/g, '');
            fragment.children.push(button);
        }
        return fragment;
    };

    class FakeElement extends FakeNode {
        constructor(tagName = 'div') {
            super();
            this.tagName = String(tagName).toLowerCase();
            this.children = [];
            this.style = {};
            this.className = '';
            this.classList = new FakeClassList();
            this.textContent = '';
            this.id = '';
            this.type = '';
            this.disabled = false;
            this.hidden = false;
            this.attributes = new Map();
            this.onclick = null;
            this.focusCount = 0;
            this._innerHTML = '';
            if (this.tagName === 'template') {
                this.content = { cloneNode: () => parseButtons(this._innerHTML) };
            }
        }
        set innerHTML(value) {
            this._innerHTML = String(value);
            if (this.tagName === 'template') __state.templateHtml.push(this._innerHTML);
        }
        get innerHTML() { return this._innerHTML; }
        append(...nodes) { nodes.forEach((node) => this.appendChild(node)); }
        appendChild(node) {
            if (node?.isFragment) {
                for (const child of node.children) this.appendChild(child);
                return node;
            }
            node.parentElement = this;
            this.children.push(node);
            connectTree(node, this.isConnected);
            return node;
        }
        replaceChildren(...nodes) {
            for (const child of this.children) connectTree(child, false);
            this.children = [];
            this.append(...nodes);
        }
        setAttribute(name, value) { this.attributes.set(name, String(value)); }
        getAttribute(name) { return this.attributes.get(name) ?? null; }
        removeAttribute(name) { this.attributes.delete(name); }
        matches(selector) {
            if (selector.startsWith('#')) return this.id === selector.slice(1);
            if (selector.startsWith('.')) {
                return this.className.split(/\s+/).includes(selector.slice(1));
            }
            return false;
        }
        descendants() {
            const result = [];
            const visit = (node) => {
                for (const child of node.children) {
                    result.push(child);
                    visit(child);
                }
            };
            visit(this);
            return result;
        }
        querySelector(selector) {
            return this.descendants().find((node) => node.matches(selector)) || null;
        }
        querySelectorAll(selector) {
            const nodes = this.descendants();
            if (selector.includes('button:not([disabled])')) {
                const focusableTags = new Set(['button', 'a', 'input', 'select', 'textarea']);
                return nodes.filter((node) =>
                    !node.disabled
                    && !node.hidden
                    && (focusableTags.has(node.tagName)
                        || (node.getAttribute('tabindex') !== null
                            && node.getAttribute('tabindex') !== '-1')),
                );
            }
            return nodes.filter((node) => node.matches(selector));
        }
        focus() {
            this.focusCount += 1;
            document.activeElement = this;
        }
        click(target = this) { return this.onclick?.({ target }); }
    }

    const listeners = new Map();
    const overlay = new FakeElement('div');
    overlay.id = 'modal-overlay';
    overlay.style.display = 'none';
    const content = new FakeElement('div');
    content.id = 'modal-content';
    overlay.appendChild(content);
    connectTree(overlay, true);
    const documentBody = new FakeElement('body');
    connectTree(documentBody, true);
    const trigger = new FakeElement('button');
    trigger.id = 'trigger';
    connectTree(trigger, true);

    globalThis.document = {
        body: documentBody,
        activeElement: trigger,
        createElement: (tagName) => new FakeElement(tagName),
        getElementById(id) {
            if (id === 'modal-overlay') return overlay;
            if (id === 'modal-content') return content;
            return null;
        },
        addEventListener(type, callback) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(callback);
        },
        removeEventListener(type, callback) { listeners.get(type)?.delete(callback); },
        emit(type, init = {}) {
            const event = {
                key: init.key,
                shiftKey: Boolean(init.shiftKey),
                isComposing: Boolean(init.isComposing),
                defaultPrevented: Boolean(init.defaultPrevented),
                preventDefault() { this.defaultPrevented = true; },
            };
            for (const callback of [...(listeners.get(type) || [])]) callback(event);
            return event;
        },
        listenerCount(type) { return listeners.get(type)?.size || 0; },
    };
    globalThis.Node = FakeNode;
    globalThis.__FakeElement = FakeElement;
    globalThis.__overlay = overlay;
    globalThis.__content = content;
    globalThis.__trigger = trigger;
"""


def _run_modal_client(script: str) -> None:
    """在最小 DOM 桩中执行模态框真实 ESM 模块。"""

    assert_node_esm_contract(
        MODAL_CLIENT,
        script,
        cwd   = ROOT,
        setup = MODAL_SETUP,
    )


def test_old_modal_completion_preserves_new_instance_and_consumed_escape():
    _run_modal_client(r"""
        const oldForm = client.showModal('旧表单', client.safeHtml('<p>旧草稿</p>'));
        client.closeModal(oldForm);
        const newForm = client.showModal('新表单', client.safeHtml('<p>新草稿</p>'));
        client.closeModal(oldForm);
        assert.equal(newForm.isConnected, true);
        assert.equal(__overlay.style.display, 'flex');
        document.emit('keydown', { key: 'Escape', defaultPrevented: true });
        assert.equal(newForm.isConnected, true);
        client.closeModal(newForm);
        assert.equal(__overlay.style.display, 'none');
    """)


def test_confirm_modal_settles_once_and_escapes_all_visible_values() -> None:
    """确认、取消和 Escape 应各自只结算一次，HTML 中的文案必须转义。"""

    _run_modal_client(
        r"""
        const attack = '</p><script>bad()</script>';
        const cancelled = client.showConfirmModal({
            title: attack,
            message: attack,
            cancelText: attack,
            confirmText: attack,
            tone: 'info',
        });
        assert.equal(__content.querySelector('#modal-title').textContent, attack);
        const cancelButton = __content.querySelector('#confirm-cancel');
        assert.equal(cancelButton.type, 'button');
        cancelButton.click();
        cancelButton.click();
        assert.equal(await cancelled, false);

        const generatedHtml = __state.templateHtml.join('\n');
        assert.ok(generatedHtml.includes('&lt;/p&gt;&lt;script&gt;bad()&lt;/script&gt;'));
        assert.ok(!generatedHtml.includes('<script>'));
        assert.ok(generatedHtml.includes('confirm-modal-icon-info'));
        assert.ok(!generatedHtml.includes('style='));

        const confirmed = client.showConfirmModal({ tone: 'danger' });
        __content.querySelector('#confirm-ok').click();
        assert.equal(await confirmed, true);
        assert.ok(__state.templateHtml.join('\n').includes('confirm-modal-icon-danger'));

        const escaped = client.showConfirmModal();
        document.emit('keydown', { key: 'Escape' });
        assert.equal(await escaped, false);
        """
    )
