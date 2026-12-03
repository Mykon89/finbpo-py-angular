import { Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { BrlPipe, DataBrPipe } from '../core/formato';
import { Comissao, ExtratoComissao, ExtratoImportado } from '../core/models';

const hoje = new Date();
const iso = (d: Date) => d.toISOString().slice(0, 10);

@Component({
  selector: 'app-extratos',
  imports: [FormsModule, BrlPipe, DataBrPipe],
  template: `
    <header class="cabecalho">
      <h1>Extratos das seguradoras</h1>
      <div class="acoes-topo">
        <label class="botao">
          {{ importandoExt() ? 'Lendo extratos…' : 'Importar extratos' }}
          <input type="file" multiple hidden (change)="importarExtratos($event)" />
        </label>
      </div>
    </header>
    @if (erro()) {
      <p class="erro">{{ erro() }}</p>
    }
    @if (extratosImportados().length) {
      <section class="cartao sem-padding aviso">
        <h2>
          Extratos lidos
          <button type="button" class="link" (click)="extratosImportados.set([])">fechar</button>
        </h2>
        <table>
          <tbody>
            @for (x of extratosImportados(); track $index) {
              <tr>
                <td>
                  <strong>{{ x.descricao || x.codigo || x.arquivo }}</strong>
                  <div class="sutil pequeno">{{ x.arquivo }}</div>
                  @if (x.resumo) {
                    <div class="pequeno">→ {{ x.resumo }}</div>
                  }
                </td>
                @if (x.erro) {
                  <td colspan="4" class="neg">{{ x.erro }}</td>
                } @else {
                  <td>{{ x.data | dataBr }}</td>
                  <td class="num">bruto {{ x.bruto | brl }} · líquido {{ x.liquido | brl }}</td>
                  <td>
                    @if (x.ja_importado) {
                      <span class="status" data-s="pago">já importado</span>
                    } @else {
                      {{ x.gravadas }} lançamentos
                    }
                  </td>
                  <td>
                    @for (d of x.divergencias; track d) {
                      <div class="neg">⚠ {{ d }}</div>
                    }
                    @if (x.sem_vinculo.length) {
                      <div class="neg">
                        {{ x.sem_vinculo.length }} sem vínculo:
                        {{ x.sem_vinculo.slice(0, 4).join('; ')
                        }}{{
                          x.sem_vinculo.length > 4
                            ? ' e mais ' +
                              (x.sem_vinculo.length - 4) +
                              ' (filtro "sem produtor/parceiro")'
                            : ''
                        }}
                      </div>
                    }
                    @for (a of x.avisos; track a) {
                      <div class="sutil pequeno">{{ a }}</div>
                    }
                  </td>
                }
              </tr>
            }
          </tbody>
        </table>
      </section>
    }

    <section class="grade-kpi">
      <div class="cartao kpi">
        <span>A receber</span><strong class="neg">{{ total('A RECEBER') | brl }}</strong>
      </div>
      <div class="cartao kpi">
        <span>Recebido no período</span><strong class="pos">{{ total('RECEBIDO') | brl }}</strong>
      </div>
      <div class="cartao kpi">
        <span>Divergente</span><strong>{{ total('DIVERGENTE') | brl }}</strong>
      </div>
      <div class="cartao kpi">
        <span>Extratos</span><strong>{{ filtrados().length }}</strong>
      </div>
    </section>

    <div class="barra-filtros cartao">
      <label>De <input type="date" [ngModel]="de()" (ngModelChange)="de.set($event)" /></label>
      <label>Até <input type="date" [ngModel]="ate()" (ngModelChange)="ate.set($event)" /></label>
      <label
        >Seguradora
        <select [ngModel]="seg()" (ngModelChange)="seg.set($event)">
          <option value="">Todas</option>
          @for (s of seguradoras(); track s) {
            <option [value]="s">{{ s }}</option>
          }
        </select>
      </label>
      <label
        >Situação
        <select [ngModel]="sit()" (ngModelChange)="sit.set($event)">
          <option value="">Todas</option>
          <option value="A RECEBER">A receber</option>
          <option value="RECEBIDO">Recebido</option>
          <option value="DIVERGENTE">Divergente</option>
        </select>
      </label>
    </div>

    <section class="cartao sem-padding">
      <table>
        <thead>
          <tr>
            <th>Data</th>
            <th>Seguradora</th>
            <th>Extrato</th>
            <th class="num">Bruto</th>
            <th class="num">Líquido</th>
            <th class="num">Linhas</th>
            <th>Situação</th>
            <th class="num">Recebido</th>
            <th>Arquivo</th>
          </tr>
        </thead>
        <tbody>
          @for (e of filtrados(); track e.id) {
            <tr class="clicavel" [class.selecionado]="aberto() === e.id" (click)="abrir(e)">
              <td>{{ e.data | dataBr }}</td>
              <td>{{ e.seguradora }}</td>
              <td>
                {{ e.documento || e.codigo }}
                @if (e.documento) {
                  <div class="sutil pequeno">{{ e.codigo }}</div>
                }
              </td>
              <td class="num">{{ e.bruto | brl }}</td>
              <td class="num">{{ e.liquido | brl }}</td>
              <td class="num">{{ e.linhas }}</td>
              <td>
                <span class="status" [attr.data-s]="css(e.situacao)">{{ e.situacao }}</span>
              </td>
              <td class="num">
                {{ e.recebido_valor | brl }}
                @if (e.recebido_em) {
                  <div class="sutil pequeno">{{ e.recebido_em | dataBr }}</div>
                }
              </td>
              <td class="pequeno">{{ e.arquivo }}</td>
            </tr>
            @if (aberto() === e.id) {
              <tr class="detalhe">
                <td colspan="9">
                  <table>
                    <thead>
                      <tr>
                        <th>Segurado</th>
                        <th>Apólice</th>
                        <th>Ramo</th>
                        <th>Parcela</th>
                        <th class="num">Bruta</th>
                        <th class="num">Líquida</th>
                        <th>Origem / produtor / parceiro</th>
                      </tr>
                    </thead>
                    <tbody>
                      @for (l of linhas(); track l.id) {
                        <tr>
                          <td>{{ l.cliente }}</td>
                          <td>{{ l.apolice }}</td>
                          <td>{{ l.ramo_detalhe ?? l.ramo }}</td>
                          <td>{{ l.parcela_texto ?? l.parcela }}</td>
                          <td class="num" [class.neg]="+l.bruta < 0">{{ l.bruta | brl }}</td>
                          <td class="num">{{ l.liquida | brl }}</td>
                          <td class="pequeno">
                            {{ l.origem || '—' }} / {{ l.produtor || '—' }} /
                            {{ l.parceiro || '—' }}
                          </td>
                        </tr>
                      } @empty {
                        <tr>
                          <td colspan="7" class="sutil">Carregando…</td>
                        </tr>
                      }
                    </tbody>
                  </table>
                </td>
              </tr>
            }
          } @empty {
            <tr>
              <td colspan="9" class="sutil">Nenhum extrato no período.</td>
            </tr>
          }
        </tbody>
      </table>
    </section>
  `,
  styles: `
    .acoes-topo {
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
    }
    .botao {
      cursor: pointer;
      padding: 8px 12px;
      border-radius: 8px;
      background: var(--primaria, #2563eb);
      color: #fff;
      font-weight: 600;
    }
    .aviso {
      margin-bottom: 16px;
    }
    .fech {
      margin-bottom: 16px;
    }
    .fech summary {
      cursor: pointer;
    }
    .fech-form {
      display: flex;
      gap: 12px;
      align-items: end;
      flex-wrap: wrap;
      margin-top: 12px;
    }
    .fech-form .largo {
      flex: 1 1 320px;
    }
    .fech-form .largo input {
      width: 100%;
    }
    .arquivo {
      cursor: pointer;
    }
    .secundario {
      background: transparent;
      color: var(--primaria, #2563eb);
      border: 1px solid currentColor;
    }
    .grade-kpi {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .kpi {
      display: flex;
      flex-direction: column;
      gap: 4px;
      text-align: left;
      font: inherit;
      color: inherit;
    }
    .kpi span,
    .kpi small {
      font-size: 0.8rem;
      color: var(--texto-sutil);
    }
    .kpi strong {
      font-size: 1.3rem;
      font-variant-numeric: tabular-nums;
    }
    .clicavel {
      cursor: pointer;
    }
    .duas-colunas {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
      align-items: start;
      margin-bottom: 16px;
    }
    section.cartao {
      margin-bottom: 16px;
      overflow-x: auto;
    }
    h2 {
      padding: 12px 12px 0;
      font-size: 0.95rem;
    }
    .cabecalho-tabela {
      display: flex;
      justify-content: space-between;
      align-items: end;
      gap: 12px;
      padding-right: 12px;
      flex-wrap: wrap;
    }
    .neg {
      color: var(--negativo);
    }
    .barra-filtros {
      display: flex;
      flex-wrap: wrap;
      gap: 8px 12px;
      align-items: end;
      padding: 8px 16px;
    }
    .barra-filtros label {
      display: flex;
      flex-direction: column;
      font-size: 0.75rem;
      gap: 2px;
    }
    .totais {
      padding: 0 16px 8px;
      font-size: 0.85rem;
    }
    .alerta td,
    .kpi.alerta strong {
      color: var(--negativo);
    }
    .selecionado td {
      background: var(--fundo-sutil);
    }
    .vinculo {
      width: 110px;
      text-transform: uppercase;
    }
    .pequeno {
      font-size: 0.78rem;
      font-weight: normal;
    }
    .rodape {
      padding: 0 12px 12px;
    }
    @media (max-width: 900px) {
      .duas-colunas {
        grid-template-columns: 1fr;
      }
    }

    .clicavel {
      cursor: pointer;
    }
    .detalhe > td {
      background: rgba(127, 127, 127, 0.06);
      padding: 8px 16px;
    }
    .barra-filtros {
      display: flex;
      flex-wrap: wrap;
      gap: 8px 12px;
      align-items: end;
      margin-bottom: 12px;
    }
    .barra-filtros label {
      display: flex;
      flex-direction: column;
      font-size: 0.75rem;
      gap: 2px;
    }
  `,
})
export class Extratos {
  private api = inject(Api);
  private ent = inject(EntidadeAtual);
  de = signal(iso(new Date(hoje.getFullYear(), hoje.getMonth() - 2, 1)));
  ate = signal(iso(hoje));
  seg = signal('');
  sit = signal('');
  extratos = signal<ExtratoComissao[]>([]);
  aberto = signal<number | null>(null);
  linhas = signal<Comissao[]>([]);
  erro = signal('');
  importandoExt = signal(false);
  extratosImportados = signal<ExtratoImportado[]>([]);
  seguradoras = computed(() => [...new Set(this.extratos().map((e) => e.seguradora))].sort());
  filtrados = computed(() =>
    this.extratos()
      .filter(
        (e) =>
          (!this.seg() || e.seguradora === this.seg()) &&
          (!this.sit() || e.situacao === this.sit()),
      )
      .sort((a, b) => b.data.localeCompare(a.data)),
  );

  constructor() {
    effect(() => this.carregar());
  }

  carregar() {
    const eid = this.ent.id();
    if (!eid) return;
    this.api
      .extratosComissao(eid, undefined, undefined, this.de() || undefined, this.ate() || undefined)
      .subscribe({
        next: (e) => this.extratos.set(e),
        error: (e) => this.erro.set(mensagemErro(e)),
      });
  }

  total(sit: string) {
    return this.filtrados()
      .filter((e) => e.situacao === sit)
      .reduce(
        (s, e) => s + Number(sit === 'RECEBIDO' ? (e.recebido_valor ?? e.liquido) : e.liquido),
        0,
      );
  }

  css(s: string) {
    return s === 'RECEBIDO' ? 'pago' : s === 'DIVERGENTE' ? 'cancelado' : 'aberto';
  }

  abrir(e: ExtratoComissao) {
    if (this.aberto() === e.id) return this.aberto.set(null);
    this.aberto.set(e.id);
    this.linhas.set([]);
    this.api
      .comissoes(this.ent.id()!, { extrato_id: e.id, limite: 5000 })
      .subscribe((l) => this.linhas.set(l));
  }

  importarExtratos(ev: Event) {
    const input = ev.target as HTMLInputElement;
    const arquivos = Array.from(input.files ?? []);
    const eid = this.ent.id();
    input.value = '';
    if (!arquivos.length || !eid) return;
    this.importandoExt.set(true);
    this.api.importarExtratos(eid, arquivos).subscribe({
      next: (r) => {
        this.extratosImportados.set(r);
        this.importandoExt.set(false);
        this.carregar();
      },
      error: (e) => {
        this.erro.set(mensagemErro(e));
        this.importandoExt.set(false);
      },
    });
  }
}
