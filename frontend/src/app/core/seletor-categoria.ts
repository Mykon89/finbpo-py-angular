import { Component, computed, forwardRef, input, signal } from '@angular/core';
import { ControlValueAccessor, NG_VALUE_ACCESSOR } from '@angular/forms';
import { Categoria } from './models';

const semAcento = (t: string) =>
  t
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase();

/**
 * Escolha de categoria: em ordem alfabética, com busca e as sugeridas no topo.
 * Uso: <app-categoria [categorias]="lista" [sugeridas]="[3, 7]" [(ngModel)]="x.categoria_id" />
 */
@Component({
  selector: 'app-categoria',
  providers: [
    { provide: NG_VALUE_ACCESSOR, useExisting: forwardRef(() => SeletorCategoria), multi: true },
  ],
  template: `
    <span class="seletor">
      @if (busca()) {
        <input
          type="search"
          class="busca"
          placeholder="Buscar categoria…"
          [value]="filtro()"
          (input)="filtrar($any($event.target).value)"
          [disabled]="desabilitado()"
          aria-label="Buscar categoria"
        />
      }
      <select
        [value]="chave()"
        (change)="escolher($any($event.target).value)"
        (blur)="tocado()"
        [disabled]="desabilitado()"
        [attr.aria-label]="rotulo()"
      >
        <option value="">{{ vazio() }}</option>
        @if (topo().length) {
          <optgroup label="Sugeridas">
            @for (c of topo(); track c.id) {
              <option [value]="'' + c.id">{{ c.nome }}</option>
            }
          </optgroup>
          <optgroup label="Todas (A–Z)">
            @for (c of resto(); track c.id) {
              <option [value]="'' + c.id">{{ c.nome }}</option>
            }
          </optgroup>
        } @else {
          @for (c of resto(); track c.id) {
            <option [value]="'' + c.id">{{ c.nome }}</option>
          }
        }
      </select>
    </span>
  `,
  styles: `
    .seletor {
      display: inline-flex;
      gap: 0.4rem;
      flex-wrap: wrap;
      align-items: center;
    }
    .busca {
      min-width: 9rem;
      max-width: 14rem;
    }
  `,
})
export class SeletorCategoria implements ControlValueAccessor {
  categorias = input<Categoria[]>([]);
  sugeridas = input<number[] | null | undefined>([]);
  vazio = input('Escolha a categoria…');
  rotulo = input('Categoria');
  busca = input(true);
  /** Mostra também as inativas (para não sumir a categoria já escolhida). */
  incluirInativas = input(false);

  valor = signal<number | null>(null);
  filtro = signal('');
  desabilitado = signal(false);
  chave = computed(() => (this.valor() == null ? '' : String(this.valor())));

  private onChange: (v: number | null) => void = () => {};
  private onTouched: () => void = () => {};

  private visiveis = computed(() => {
    const f = semAcento(this.filtro().trim());
    const atual = this.valor();
    return [...this.categorias()]
      .filter((c) => c.ativo || this.incluirInativas() || c.id === atual)
      .filter((c) => !f || semAcento(c.nome).includes(f) || c.id === atual)
      .sort((a, b) => a.nome.localeCompare(b.nome, 'pt-BR', { sensitivity: 'base' }));
  });
  topo = computed(() => {
    const ids = this.sugeridas() ?? [];
    const v = this.visiveis();
    return ids.map((id) => v.find((c) => c.id === id)).filter((c): c is Categoria => !!c);
  });
  resto = computed(() => {
    const t = new Set(this.topo().map((c) => c.id));
    return this.visiveis().filter((c) => !t.has(c.id));
  });

  filtrar(texto: string) {
    this.filtro.set(texto);
    // a busca já escolhe a primeira que aparece (Enter não é preciso)
    const primeira = this.topo()[0] ?? this.resto()[0];
    if (texto.trim() && primeira && primeira.id !== this.valor()) this.escolher(String(primeira.id));
  }

  escolher(v: string) {
    const id = v ? Number(v) : null;
    this.valor.set(id);
    this.onChange(id);
  }

  tocado() {
    this.onTouched();
  }

  writeValue(v: number | null | undefined): void {
    this.valor.set(v ?? null);
  }
  registerOnChange(fn: (v: number | null) => void): void {
    this.onChange = fn;
  }
  registerOnTouched(fn: () => void): void {
    this.onTouched = fn;
  }
  setDisabledState(d: boolean): void {
    this.desabilitado.set(d);
  }
}
