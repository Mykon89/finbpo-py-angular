import { Component, HostListener } from '@angular/core';
import { RouterOutlet } from '@angular/router';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet],
  template: '<router-outlet />',
})
export class App {
  /** Célula de tabela cortada ("…"): ao passar o mouse, mostra o texto inteiro. */
  @HostListener('document:mouseover', ['$event'])
  tooltipCelula(ev: MouseEvent) {
    const alvo = ev.target as HTMLElement | null;
    const td = alvo?.closest?.('tbody td') as HTMLElement | null;
    if (!td || td.hasAttribute('colspan')) return;
    const el = [alvo!, td].find((x) => x.scrollWidth > x.clientWidth + 1);
    if (el && !el.getAttribute('title')) {
      el.setAttribute('title', (td.innerText || '').replace(/\s+/g, ' ').trim());
      el.dataset['tituloAuto'] = '1';
    }
  }
}
