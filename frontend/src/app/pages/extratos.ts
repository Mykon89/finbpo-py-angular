import { Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { BrlPipe, DataBrPipe } from '../core/formato';
import { Comissao, ExtratoComissao, ExtratoImportado, FormatoExtrato } from '../core/models';

const hoje = new Date();
const iso = (d: Date) => d.toISOString().slice(0, 10);

@Component({
  selector: 'app-extratos',
  imports: [FormsModule, BrlPipe, DataBrPipe],
  template: `
    <header class="cabecalho">
      <h1>Extratos das seguradoras</h1>
      <div class="acoes-topo">
        <button type="button" class="botao secundario" (click)="abrirFormatos()">
          Formatos aceitos
        </button>
        <label class="botao">
          {{ importandoExt() ? 'Lendo extratos…' : 'Importar extratos' }}
          <input type="file" multiple hidden (change)="importarExtratos($event)" />
        </label>
      </div>
    </header>
    @if (erro()) {
      <p class="erro">{{ erro() }}</p>
    }
    @if (verFormatos()) {
      <section class="cartao sem-padding aviso formatos">
        <h2>
          Formatos aceitos por seguradora
          <button type="button" class="link" (click)="verFormatos.set(false)">fechar</button>
        </h2>
        <p class="sutil pequeno dica">
          A seguradora e a data são reconhecidas pelo conteúdo do arquivo; o nome pode variar (um
          dia, um período como <code>01-11_A_09-11</code> ou o mês). Use o nome com a data
          (DD-MM-AAAA) quando a observação pedir: nesses casos ela não vem dentro do arquivo.
        </p>
        <table>
          <thead>
            <tr>
              <th>Seguradora</th>
              <th>Arquivo</th>
              <th>Exemplos de nome</th>
              <th>Observação</th>
            </tr>
          </thead>
          <tbody>
            @for (f of formatos(); track f.seguradora) {
              <tr>
                <td>
                  <strong>{{ f.seguradora }}</strong>
                </td>
                <td>
                  @for (a of f.arquivos; track a) {
                    <span class="ext-tag">.{{ a.toLowerCase() }}</span>
                  }
                </td>
                <td class="pequeno">
                  @for (x of f.exemplos; track x) {
                    <div>
                      <code>{{ x }}</code>
                    </div>
                  }
                </td>
                <td class="pequeno">{{ f.obs }}</td>
              </tr>
            }
          </tbody>
        </table>
      </section>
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

    <div class="barra-filtros cartao">
      <label>Mês <input type="month" [ngModel]="mes()" (ngModelChange)="mes.set($event)" /></label>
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
        >Extrato
        <select [ngModel]="ext()" (ngModelChange)="ext.set($event)">
          <option value="">Todos</option>
          @for (x of extratosDoMes(); track x.id) {
            <option [value]="x.codigo">
              {{ x.codigo }} · {{ x.liquido | brl }} · {{ x.situacao }}
            </option>
          }
        </select>
      </label>
      <label
        >Produtor
        <select [ngModel]="prod()" (ngModelChange)="prod.set($event)">
          <option value="">Todos</option>
          @for (s of produtores(); track s) {
            <option [value]="s">{{ s }}</option>
          }
        </select>
      </label>
      <label class="largo"
        >Buscar
        <input
          placeholder="Cliente, apólice, parceiro"
          [ngModel]="busca()"
          (ngModelChange)="busca.set($event)"
      /></label>
      <button type="button" class="botao" (click)="exportar()">Exportar .xlsx</button>
      @if (ext()) {
        <button
          type="button"
          class="botao"
          (click)="baixarMd()"
          title="Texto que o sistema leu do arquivo"
        >
          Ver arquivo {{ ext() }} (.md)
        </button>
      }
    </div>

    <section class="grade-kpi">
      <div class="cartao kpi">
        <span>Lançamentos</span><strong>{{ tot().qtd }}</strong>
        <small>{{ extratosDoMes().length }} extrato(s) no mês</small>
      </div>
      <div class="cartao kpi">
        <span>C. bruta</span><strong>{{ tot().bruta | brl }}</strong>
      </div>
      <div class="cartao kpi">
        <span>Imposto</span><strong>{{ tot().imposto | brl }}</strong>
      </div>
      <div class="cartao kpi">
        <span>C. líquida</span><strong class="pos">{{ tot().liquida | brl }}</strong>
      </div>
      <div class="cartao kpi">
        <span>Extratos recebidos no banco</span>
        <strong>{{ recebidos().qtd }} / {{ extratosDoMes().length }}</strong>
        <small>a receber {{ recebidos().aReceber | brl }}</small>
      </div>
    </section>

    <section class="cartao sem-padding tabela">
      <table>
        <thead>
          <tr>
            <th>Dt extrato</th>
            <th>Proposta / apólice</th>
            <th>Seg</th>
            <th>Ramo</th>
            <th>Cliente</th>
            <th class="num">C. bruta</th>
            <th class="num">Imp</th>
            <th class="num">C. líquida</th>
            <th>Origem</th>
            <th>Produtor</th>
            <th>Parceiro</th>
            <th>Obs</th>
            <th>Parcela</th>
            <th>Extrato</th>
          </tr>
        </thead>
        <tbody>
          @for (l of filtradas(); track l.id) {
            <tr>
              <td>{{ l.data | dataBr }}</td>
              <td>{{ l.apolice }}</td>
              <td>{{ l.seguradora }}</td>
              <td>{{ l.ramo_detalhe ?? l.ramo }}</td>
              <td class="cliente">{{ l.cliente }}</td>
              <td class="num" [class.neg]="+l.bruta < 0">{{ l.bruta | brl }}</td>
              <td class="num">{{ l.imposto | brl }}</td>
              <td class="num" [class.neg]="+l.liquida < 0">{{ l.liquida | brl }}</td>
              <td>{{ l.origem }}</td>
              <td>{{ l.produtor }}</td>
              <td>{{ l.parceiro }}</td>
              <td class="pequeno obs">{{ l.observacao }}</td>
              <td>{{ l.parcela_texto ?? l.parcela }}</td>
              <td>
                @if (l.extrato_codigo) {
                  <button
                    type="button"
                    class="ext"
                    [class.recebido]="l.recebida"
                    [title]="l.recebida ? 'Já caiu no banco' : 'Ainda não caiu no banco'"
                    (click)="ext.set(ext() === l.extrato_codigo ? '' : l.extrato_codigo!)"
                  >
                    {{ l.extrato_codigo }}
                  </button>
                }
              </td>
            </tr>
          } @empty {
            <tr>
              <td colspan="14" class="sutil">
                {{ carregando() ? 'Carregando…' : 'Nenhum lançamento no mês.' }}
              </td>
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
    .barra-filtros .largo {
      flex: 1 1 200px;
    }
    .tabela > table {
      font-size: 0.76rem;
    }
    .tabela > table > * > tr > th,
    .tabela > table > * > tr > td {
      padding: 5px 5px;
    }
    .tabela thead th {
      position: sticky;
      top: 0;
      background: var(--cartao);
      white-space: nowrap;
    }
    .cliente {
      min-width: 150px;
      max-width: 220px;
    }
    .obs {
      max-width: 120px;
    }
    .tabela tbody td {
      max-width: 120px;
    }
    .tabela tbody td.cliente {
      max-width: 180px;
    }
    .tabela tbody td:last-child {
      max-width: none;
      overflow: visible;
    }
    .pos {
      color: #15803d;
    }
    .ext {
      border: 1px solid var(--borda);
      background: rgba(234, 179, 8, 0.15);
      border-radius: 6px;
      padding: 1px 6px;
      font: inherit;
      font-size: 0.75rem;
      white-space: nowrap;
      cursor: pointer;
      color: inherit;
    }
    .ext-tag {
      display: inline-block;
      border: 1px solid var(--borda);
      border-radius: 6px;
      padding: 0 6px;
      margin-right: 4px;
      font-size: 0.75rem;
      font-weight: 600;
    }
    .formatos .dica {
      padding: 0 12px;
    }
    .ext.recebido {
      background: rgba(22, 163, 74, 0.15);
    }
  `,
})
export class Extratos {
  private api = inject(Api);
  private ent = inject(EntidadeAtual);
  mes = signal(iso(hoje).slice(0, 7));
  seg = signal('');
  ext = signal('');
  prod = signal('');
  busca = signal('');
  linhas = signal<Comissao[]>([]);
  extratos = signal<ExtratoComissao[]>([]);
  carregando = signal(false);
  erro = signal('');
  importandoExt = signal(false);
  extratosImportados = signal<ExtratoImportado[]>([]);
  verFormatos = signal(false);
  formatos = signal<FormatoExtrato[]>([]);
  seguradoras = computed(() => [...new Set(this.linhas().map((l) => l.seguradora))].sort());
  produtores = computed(() =>
    [
      ...new Set(
        this.linhas()
          .map((l) => l.produtor)
          .filter((x): x is string => !!x),
      ),
    ].sort(),
  );
  extratosDoMes = computed(() =>
    this.extratos()
      .filter((e) => !this.seg() || e.seguradora === this.seg())
      .sort((a, b) => a.data.localeCompare(b.data) || a.codigo.localeCompare(b.codigo)),
  );
  filtradas = computed(() => {
    const b = this.busca().trim().toUpperCase();
    return this.linhas().filter(
      (l) =>
        (!this.seg() || l.seguradora === this.seg()) &&
        (!this.ext() || l.extrato_codigo === this.ext()) &&
        (!this.prod() || l.produtor === this.prod()) &&
        (!b || [l.cliente, l.apolice, l.parceiro].some((t) => (t ?? '').toUpperCase().includes(b))),
    );
  });
  tot = computed(() => {
    const l = this.filtradas();
    return {
      qtd: l.length,
      bruta: l.reduce((s, x) => s + Number(x.bruta), 0),
      imposto: l.reduce((s, x) => s + Number(x.imposto), 0),
      liquida: l.reduce((s, x) => s + Number(x.liquida), 0),
    };
  });
  recebidos = computed(() => {
    const l = this.extratosDoMes();
    return {
      qtd: l.filter((e) => e.situacao === 'RECEBIDO').length,
      aReceber: l
        .filter((e) => e.situacao !== 'RECEBIDO')
        .reduce((s, e) => s + Number(e.liquido), 0),
    };
  });

  constructor() {
    effect(() => this.carregar());
  }

  carregar() {
    const eid = this.ent.id();
    const mes = this.mes();
    if (!eid || !mes) return;
    const [a, m] = mes.split('-').map(Number);
    const fim = iso(new Date(Date.UTC(a, m, 0)));
    this.carregando.set(true);
    this.api.comissoes(eid, { mes, limite: 10000 }).subscribe({
      next: (l) => {
        this.linhas.set(l);
        this.carregando.set(false);
      },
      error: (e) => {
        this.erro.set(mensagemErro(e));
        this.carregando.set(false);
      },
    });
    this.api
      .extratosComissao(eid, undefined, undefined, `${mes}-01`, fim)
      .subscribe((e) => this.extratos.set(e));
  }

  abrirFormatos() {
    this.verFormatos.set(!this.verFormatos());
    const eid = this.ent.id();
    if (this.formatos().length || !eid) return;
    this.api.formatosExtratos(eid).subscribe((f) => this.formatos.set(f));
  }

  exportar() {
    const eid = this.ent.id();
    if (!eid) return;
    this.api
      .exportarComissoes(
        eid,
        this.filtradas().map((l) => l.id),
      )
      .subscribe((b) => {
        const url = URL.createObjectURL(b);
        const a = document.createElement('a');
        a.href = url;
        a.download = `extratos-${this.mes()}.xlsx`;
        a.click();
        URL.revokeObjectURL(url);
      });
  }

  baixarMd() {
    const eid = this.ent.id();
    const codigo = this.ext();
    if (!eid || !codigo) return;
    this.api.extratoMd(eid, codigo).subscribe({
      next: (b) => {
        const url = URL.createObjectURL(b);
        const a = document.createElement('a');
        a.href = url;
        a.download = `${codigo}.md`;
        a.click();
        URL.revokeObjectURL(url);
      },
      error: () =>
        alert(
          'Arquivo deste extrato não guardado (importado antes desta versão: reimporte para guardar).',
        ),
    });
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
