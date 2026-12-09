import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { BrlPipe, DataBrPipe, hojeIso } from '../core/formato';
import { SeletorCategoria } from '../core/seletor-categoria';
import {
  BaixaRevisao,
  Categoria,
  DocumentoEnviado,
  ExtratoComissao,
  ItemPrevisao,
  StatusTitulo,
  TipoTitulo,
  Titulo,
} from '../core/models';

@Component({
  selector: 'app-titulos',
  imports: [FormsModule, BrlPipe, DataBrPipe, SeletorCategoria],
  template: `
    <header class="cabecalho">
      <h1>{{ tipo() === 'pagar' ? 'Contas a pagar' : 'Contas a receber' }}</h1>
      @if (tipo() === 'pagar') {
        <label
          class="botao"
          title="PDF do boleto ou do recibo de salário: acerta o valor e o vencimento da previsão"
        >
          Enviar boletos/recibos
          <input
            type="file"
            accept=".pdf,image/*"
            multiple
            hidden
            (change)="enviarDocumentos($event)"
          />
        </label>
      }
      @if (tipo() === 'pagar') {
        <button type="button" (click)="abrirRevisao()">
          {{ revisao() ? 'Fechar revisão' : 'Revisar baixas automáticas' }}
        </button>
      }
      <button class="primario" type="button" (click)="formAberto.set(!formAberto())">
        {{ formAberto() ? 'Fechar' : 'Novo título' }}
      </button>
    </header>

    @if (docs().length) {
      <div class="cartao aviso">
        @for (d of docs(); track d.arquivo) {
          <div>
            <strong>{{ d.arquivo }}</strong>: {{ d.mensagem }}
          </div>
        }
        <button type="button" class="link" (click)="docs.set([])">Fechar</button>
      </div>
    }

    @if (formAberto()) {
      <form class="cartao formulario" (ngSubmit)="salvar()">
        <label class="largo"
          >Descrição <input name="descricao" [(ngModel)]="novo.descricao" required
        /></label>
        <label
          >Valor (por parcela)
          <input
            name="valor"
            type="number"
            step="0.01"
            min="0.01"
            [(ngModel)]="novo.valor"
            required
        /></label>
        <label
          >1º vencimento
          <input name="vencimento" type="date" [(ngModel)]="novo.vencimento" required
        /></label>
        <label
          >Parcelas
          <input name="parcelas" type="number" min="1" max="360" [(ngModel)]="novo.parcelas"
        /></label>
        <label
          >Categoria
          <app-categoria
            name="categoria"
            [categorias]="categorias()"
            vazio="—"
            [(ngModel)]="novo.categoria_id"
          />
        </label>
        <label class="largo"
          >Observação <input name="observacao" [(ngModel)]="novo.observacao"
        /></label>
        @if (erro()) {
          <p class="erro largo">{{ erro() }}</p>
        }
        <div class="largo"><button class="primario" type="submit">Salvar</button></div>
      </form>
    }

    @if (tipo() === 'receber' && corretora()) {
      <section class="cartao sem-padding">
        <h2 class="titulo-secao">
          Comissões a receber
          <span class="sutil pequeno">
            · extratos das seguradoras que ainda não caíram no banco ·
            <strong>{{ totalExtratos() | brl }}</strong></span
          >
        </h2>
        <table>
          <thead>
            <tr>
              <th>Data do extrato</th>
              <th>Seguradora</th>
              <th>Extrato</th>
              <th class="num">Líquido</th>
              <th class="num">Há</th>
            </tr>
          </thead>
          <tbody>
            @for (e of extratosAReceber(); track e.id) {
              <tr [class.atrasado]="dias(e.data) > 10">
                <td>{{ e.data | dataBr }}</td>
                <td>{{ e.seguradora }}</td>
                <td>{{ e.codigo }}</td>
                <td class="num">{{ e.liquido | brl }}</td>
                <td class="num">{{ dias(e.data) }} dia(s)</td>
              </tr>
            } @empty {
              <tr>
                <td colspan="5" class="sutil">Todos os extratos já caíram no banco.</td>
              </tr>
            }
          </tbody>
        </table>
        <p class="sutil pequeno rodape">
          Sai da lista sozinho quando a conciliação encontra o crédito no banco. Em vermelho: mais
          de 10 dias.
        </p>
      </section>

      <section class="cartao sem-padding">
        <h2 class="titulo-secao">
          A receber previsto
          <span class="sutil pequeno">
            · próximos 3 meses (parcelas restantes, recorrentes e propostas fechadas) ·
            <strong>{{ totalPrevisto() | brl }}</strong></span
          >
        </h2>
        <table>
          <thead>
            <tr>
              <th>Mês</th>
              <th>Seguradora</th>
              <th>Cliente</th>
              <th>Ramo</th>
              <th>Tipo</th>
              <th class="num">Valor</th>
            </tr>
          </thead>
          <tbody>
            @for (i of previstos(); track $index) {
              <tr>
                <td>{{ i.mes.slice(5, 7) }}/{{ i.mes.slice(0, 4) }}</td>
                <td>{{ i.seguradora }}</td>
                <td>{{ i.cliente }}</td>
                <td>{{ i.ramo }}</td>
                <td>{{ tiposPrevisao[i.tipo] }}</td>
                <td class="num">{{ i.valor | brl }}</td>
              </tr>
            } @empty {
              <tr>
                <td colspan="6" class="sutil">Nada previsto.</td>
              </tr>
            }
          </tbody>
        </table>
      </section>
      <h2 class="titulo-secao">Outros títulos a receber</h2>
    }

    <div class="filtros">
      <input
        type="month"
        [ngModel]="mes()"
        (ngModelChange)="mes.set($event)"
        [disabled]="todos()"
        aria-label="Mês de vencimento"
      />
      <label class="chip"
        ><input type="checkbox" [checked]="todos()" (change)="todos.set(!todos())" /> Todos os
        meses</label
      >
      @if (!todos()) {
        <label class="chip"
          ><input type="checkbox" [checked]="atrasados()" (change)="atrasados.set(!atrasados())" />
          Incluir atrasados</label
        >
      }
      <span class="divisor"></span>
      @for (s of opcoesStatus; track s.valor) {
        <label class="chip"
          ><input
            type="checkbox"
            [checked]="status().includes(s.valor)"
            (change)="alternar(s.valor)"
          />
          {{ s.rotulo }}</label
        >
      }
      <span class="sutil">{{ titulos().length }} conta(s) ·</span>
      <span class="sutil"
        >Total em aberto: <strong>{{ totalAberto() | brl }}</strong></span
      >
    </div>

    @if (revisao(); as rv) {
      <section class="cartao sem-padding">
        <h2 class="titulo-secao">Contas quitadas por lançamentos do banco (últimos 6 meses)</h2>
        <p class="sutil rodape">
          Pagas antes de vencer aparecem primeiro. Confira o lançamento do banco: se não for desta
          conta, clique em Desfazer — a conta volta a ficar em aberto e o sistema não liga mais esse
          lançamento a ela.
        </p>
        <table>
          <thead>
            <tr>
              <th>Conta</th>
              <th>Vencimento</th>
              <th>Pago em</th>
              <th class="num">Dias</th>
              <th>Lançamento do banco</th>
              <th class="num">Valor pago</th>
              <th>Como</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            @for (b of rv; track b.baixa_id) {
              <tr [class.suspeita]="b.dias < -5">
                <td>{{ b.descricao }}</td>
                <td>{{ b.vencimento | dataBr }}</td>
                <td>{{ b.pago_em | dataBr }}</td>
                <td class="num">{{ b.dias }}</td>
                <td>{{ b.banco }}{{ b.favorecido ? ' · ' + b.favorecido : '' }}</td>
                <td class="num">{{ b.valor_pago | brl }}</td>
                <td class="sutil">{{ b.automatica ? 'automático: ' + b.regra : b.regra }}</td>
                <td>
                  <button type="button" class="link" (click)="desfazerRevisao(b)">Desfazer</button>
                </td>
              </tr>
            } @empty {
              <tr>
                <td colspan="8" class="sutil">
                  Nenhuma conta quitada por lançamento do banco no período.
                </td>
              </tr>
            }
          </tbody>
        </table>
      </section>
    }

    @if (edicao(); as ed) {
      <form class="cartao formulario" (ngSubmit)="salvarEdicao()">
        <strong class="largo">Editar: {{ ed.titulo.descricao }}</strong>
        <label
          >Vencimento <input name="ed_venc" type="date" [(ngModel)]="ed.vencimento" required
        /></label>
        <label
          >Valor
          <input
            name="ed_valor"
            type="number"
            step="0.01"
            min="0.01"
            [(ngModel)]="ed.valor"
            required
        /></label>
        <fieldset class="largo escopo">
          <legend>
            {{ ed.titulo.recorrencia_id ? 'Conta recorrente: aplicar em' : 'Aplicar em' }}
          </legend>
          <label
            ><input type="radio" name="ed_escopo" value="esta" [(ngModel)]="ed.escopo" /> Só
            esta</label
          >
          <label
            ><input type="radio" name="ed_escopo" value="proximas" [(ngModel)]="ed.escopo" /> Esta e
            as próximas</label
          >
          <label
            ><input type="radio" name="ed_escopo" value="todas" [(ngModel)]="ed.escopo" /> Todas em
            aberto {{ ed.titulo.recorrencia_id ? 'da recorrência' : 'desta conta' }}</label
          >
          <small class="sutil largo"
            >O vencimento muda só o dia, cada conta no seu mês. Pagas e canceladas não mudam.</small
          >
        </fieldset>
        @if (erroEdicao()) {
          <p class="erro largo">{{ erroEdicao() }}</p>
        }
        <div class="largo">
          <button class="primario" type="submit">Salvar</button>
          <button type="button" class="link" (click)="edicao.set(null)">Cancelar</button>
        </div>
      </form>
    }

    <div class="cartao sem-padding">
      <table>
        <thead>
          <tr>
            <th>Vencimento</th>
            <th>Descrição</th>
            <th>Categoria</th>
            <th class="num">Valor</th>
            <th class="num">Saldo</th>
            <th>Status</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          @for (t of titulos(); track t.id) {
            <tr [class.atrasado]="atrasado(t)">
              <td>{{ t.vencimento | dataBr }}</td>
              <td>
                {{ t.descricao }}
                @if (t.anexo_nome) {
                  <button type="button" class="link" [title]="t.anexo_nome" (click)="verAnexo(t)">
                    📎
                  </button>
                }
                @for (b of t.baixas; track b.id) {
                  <div class="sutil baixa" [title]="b.transacao_descricao || ''">
                    pago {{ b.data | dataBr }} ·
                    {{
                      b.transacao_id
                        ? 'banco: ' + (b.transacao_descricao || 'lançamento ' + b.transacao_id)
                        : 'baixa manual'
                    }}
                  </div>
                }
                @if (t.linha_digitavel && (t.status === 'aberto' || t.status === 'parcial')) {
                  <button
                    type="button"
                    class="link"
                    [title]="t.linha_digitavel"
                    (click)="copiarCodigo(t)"
                  >
                    {{ copiado() === t.id ? '✓ copiado' : 'Copiar código' }}
                  </button>
                }
              </td>
              <td>{{ nomeCategoria(t.categoria_id) }}</td>
              <td class="num">{{ t.valor | brl }}</td>
              <td class="num">{{ t.saldo | brl }}</td>
              <td>
                <span class="status" [attr.data-s]="t.status">{{ t.status }}</span>
              </td>
              <td class="acoes">
                @for (b of t.baixas; track b.id) {
                  <button
                    type="button"
                    class="link"
                    title="Desfaz a baixa: a conta volta a ficar em aberto e o lançamento do banco fica livre"
                    (click)="desfazerBaixa(t, b.id)"
                  >
                    Desfazer baixa{{ t.baixas.length > 1 ? ' ' + (b.data | dataBr) : '' }}
                  </button>
                }
                @if (t.status === 'aberto' || t.status === 'parcial') {
                  <button type="button" (click)="baixar(t)">Baixar</button>
                  <button type="button" class="link" (click)="editar(t)">Editar</button>
                  @if (!t.baixas.length) {
                    <button type="button" class="link" (click)="cancelar(t)">Cancelar</button>
                  }
                }
              </td>
            </tr>
          } @empty {
            <tr>
              <td colspan="7" class="sutil">Nenhum título</td>
            </tr>
          }
        </tbody>
      </table>
    </div>
  `,
  styles: `
    .formulario {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .largo {
      grid-column: 1 / -1;
    }
    .divisor {
      width: 1px;
      height: 20px;
      background: var(--borda, #ccc);
    }
    .titulo-secao {
      padding: 12px 16px 4px;
      font-size: 1rem;
    }
    .rodape {
      padding: 6px 16px 10px;
    }
    .filtros {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      margin-bottom: 12px;
    }
    .chip {
      display: inline-flex;
      flex-direction: row;
      gap: 4px;
      align-items: center;
      padding: 4px 10px;
      border: 1px solid var(--borda);
      border-radius: 999px;
    }
    .atrasado td:first-child {
      color: var(--negativo);
      font-weight: 600;
    }
    .escopo {
      display: flex;
      flex-wrap: wrap;
      gap: 8px 16px;
      border: 1px solid var(--borda);
      border-radius: 6px;
      padding: 8px 12px;
    }
    .escopo label {
      display: inline-flex;
      flex-direction: row;
      gap: 6px;
      align-items: center;
    }
    .suspeita td {
      color: var(--negativo);
    }
    .baixa {
      font-size: 0.8rem;
    }
    .acoes {
      white-space: nowrap;
      text-align: right;
    }
  `,
})
export class Titulos {
  private api = inject(Api);
  private ent = inject(EntidadeAtual);
  readonly tipo = input.required<TipoTitulo>();

  titulos = signal<Titulo[]>([]);
  categorias = signal<Categoria[]>([]);
  status = signal<StatusTitulo[]>(['aberto', 'parcial']);
  corretora = computed(() => this.ent.atual()?.segmento === 'corretora');
  extratosAReceber = signal<ExtratoComissao[]>([]);
  previstos = signal<ItemPrevisao[]>([]);
  totalExtratos = computed(() =>
    this.extratosAReceber().reduce((s, e) => s + Number(e.liquido), 0),
  );
  totalPrevisto = computed(() => this.previstos().reduce((s, i) => s + Number(i.valor), 0));
  readonly tiposPrevisao: Record<string, string> = {
    parcela: 'Parcela',
    recorrente: 'Recorrente',
    proposta: 'Proposta fechada',
  };
  mes = signal(hojeIso().slice(0, 7));
  todos = signal(false);
  atrasados = signal(true);
  formAberto = signal(false);
  docs = signal<DocumentoEnviado[]>([]);

  enviarDocumentos(ev: Event) {
    const inp = ev.target as HTMLInputElement;
    const arqs = Array.from(inp.files ?? []);
    inp.value = '';
    const eid = this.ent.id();
    if (!eid || !arqs.length) return;
    this.api.enviarDocumentos(eid, arqs).subscribe({
      next: (r) => {
        this.docs.set(r);
        this.carregar();
      },
      error: (e) => alert(mensagemErro(e)),
    });
  }

  copiado = signal<number | null>(null);
  copiarCodigo(t: Titulo) {
    const codigo = (t.linha_digitavel ?? '').replace(/\D/g, '');
    navigator.clipboard.writeText(codigo).then(
      () => {
        this.copiado.set(t.id);
        setTimeout(() => this.copiado.set(null), 3000);
      },
      () => prompt('Copie o código do boleto:', codigo),
    );
  }

  verAnexo(t: Titulo) {
    const eid = this.ent.id();
    if (!eid) return;
    this.api.anexoTitulo(eid, t.id).subscribe({
      next: (b) => {
        const url = URL.createObjectURL(b);
        window.open(url, '_blank');
        setTimeout(() => URL.revokeObjectURL(url), 60000);
      },
      error: (e) => alert(mensagemErro(e)),
    });
  }
  erro = signal('');
  hoje = hojeIso();
  opcoesStatus: { valor: StatusTitulo; rotulo: string }[] = [
    { valor: 'aberto', rotulo: 'Em aberto' },
    { valor: 'parcial', rotulo: 'Parcial' },
    { valor: 'pago', rotulo: 'Pago' },
    { valor: 'cancelado', rotulo: 'Cancelado' },
  ];
  novo = this.vazio();
  totalAberto = computed(() =>
    this.titulos()
      .filter((t) => t.status === 'aberto' || t.status === 'parcial')
      .reduce((s, t) => s + Number(t.saldo), 0),
  );

  constructor() {
    effect(() => {
      const eid = this.ent.id();
      if (!eid) return;
      this.api.categorias(eid).subscribe((c) => this.categorias.set(c));
    });
    effect(() => this.carregar());
    effect(() => {
      const eid = this.ent.id();
      if (!eid || this.tipo() !== 'receber' || !this.corretora()) return;
      this.api
        .extratosComissao(eid, undefined, 'A RECEBER')
        .subscribe((e) => this.extratosAReceber.set(e.filter((x) => x.situacao === 'A RECEBER')));
      this.api.previsao(eid, 3).subscribe((p) => this.previstos.set(p.itens));
    });
  }

  dias(data: string) {
    return Math.max(0, Math.round((Date.parse(this.hoje) - Date.parse(data)) / 86400000));
  }

  carregar() {
    const eid = this.ent.id();
    if (!eid) return;
    this.api
      .titulos(eid, { tipo: this.tipo(), status: this.status(), ...this.periodo() })
      .subscribe((t) => this.titulos.set(t));
  }

  private periodo() {
    if (this.todos() || !this.mes()) return {};
    const [a, m] = this.mes().split('-').map(Number);
    const fim = new Date(a, m, 0).getDate();
    return {
      vencimento_de: `${this.mes()}-01`,
      vencimento_ate: `${this.mes()}-${String(fim).padStart(2, '0')}`,
      incluir_atrasados: this.atrasados(),
    };
  }

  alternar(s: StatusTitulo) {
    this.status.update((l) => (l.includes(s) ? l.filter((x) => x !== s) : [...l, s]));
  }

  nomeCategoria(id: number | null) {
    return this.categorias().find((c) => c.id === id)?.nome ?? '—';
  }

  atrasado(t: Titulo) {
    return (t.status === 'aberto' || t.status === 'parcial') && t.vencimento < this.hoje;
  }

  salvar() {
    const eid = this.ent.id();
    if (!eid) return;
    this.erro.set('');
    this.api.criarTitulo(eid, { ...this.novo, tipo: this.tipo() }).subscribe({
      next: () => {
        this.novo = this.vazio();
        this.formAberto.set(false);
        this.carregar();
      },
      error: (e) => this.erro.set(mensagemErro(e)),
    });
  }

  baixar(t: Titulo) {
    const data = prompt('Data da baixa (AAAA-MM-DD)', this.hoje);
    if (!data) return;
    this.api.baixarTitulo(t.entidade_id, t.id, data).subscribe({
      next: () => this.carregar(),
      error: (e) => alert(mensagemErro(e)),
    });
  }

  edicao = signal<{
    titulo: Titulo;
    vencimento: string;
    valor: number;
    escopo: 'esta' | 'proximas' | 'todas';
  } | null>(null);
  erroEdicao = signal('');

  editar(t: Titulo) {
    this.erroEdicao.set('');
    this.edicao.set({
      titulo: t,
      vencimento: t.vencimento,
      valor: Number(t.valor),
      escopo: t.recorrencia_id || t.total_parcelas > 1 ? 'proximas' : 'esta',
    });
  }

  salvarEdicao() {
    const ed = this.edicao();
    if (!ed) return;
    this.api
      .editarTitulo(ed.titulo.entidade_id, ed.titulo.id, {
        vencimento: ed.vencimento,
        valor: ed.valor,
        escopo: ed.escopo,
      })
      .subscribe({
        next: () => {
          this.edicao.set(null);
          this.carregar();
        },
        error: (e) => this.erroEdicao.set(mensagemErro(e)),
      });
  }

  revisao = signal<BaixaRevisao[] | null>(null);

  abrirRevisao() {
    const eid = this.ent.id();
    if (!eid) return;
    if (this.revisao()) return this.revisao.set(null);
    this.api.baixasAutomaticas(eid).subscribe((l) => this.revisao.set(l));
  }

  desfazerRevisao(b: BaixaRevisao) {
    const eid = this.ent.id();
    if (!eid) return;
    if (
      !confirm(
        `Desfazer a baixa de "${b.descricao}" pelo lançamento "${b.banco}"?\nA conta volta a ficar em aberto.`,
      )
    )
      return;
    this.api.estornarBaixa(eid, b.titulo_id, b.baixa_id).subscribe({
      next: () => {
        this.revisao.update((l) => (l ?? []).filter((x) => x.baixa_id !== b.baixa_id));
        this.carregar();
      },
      error: (e) => alert(mensagemErro(e)),
    });
  }

  desfazerBaixa(t: Titulo, baixaId: number) {
    if (!confirm(`Desfazer a baixa de "${t.descricao}"?\nA conta volta a ficar em aberto.`)) return;
    this.api.estornarBaixa(t.entidade_id, t.id, baixaId).subscribe({
      next: () => this.carregar(),
      error: (e) => alert(mensagemErro(e)),
    });
  }

  cancelar(t: Titulo) {
    if (!confirm(`Cancelar "${t.descricao}"?`)) return;
    this.api.cancelarTitulo(t.entidade_id, t.id).subscribe(() => this.carregar());
  }

  private vazio() {
    return {
      descricao: '',
      valor: null as number | null,
      vencimento: hojeIso(),
      parcelas: 1,
      categoria_id: null as number | null,
      observacao: '',
    };
  }
}
