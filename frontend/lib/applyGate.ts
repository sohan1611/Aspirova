// A page can hydrate one link while another still has no React handler.
export const APPLY_GATE_SCRIPT = `(function(){try{function gate(e){if(e.type==='auxclick'&&e.button!==1)return;var a=e.target.closest?.('a[data-apply-gate]');if(a&&!a.hasAttribute('data-apply-gate-ready')){e.preventDefault();window.__aspirovaPendingApply=a.getAttribute('data-apply-gate');}}document.addEventListener('click',gate,true);document.addEventListener('auxclick',gate,true);}catch(e){}})();`;

declare global {
  interface Window {
    __aspirovaApplyGateReady?: boolean;
    __aspirovaPendingApply?: string;
  }
}
