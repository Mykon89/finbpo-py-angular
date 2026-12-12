import { Component, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { forkJoin } from 'rxjs';
import { Api } from '../core/api';
import { EntidadeAtual } from '../core/entidade-atual';
import { BrlPipe, DataBrPipe } from '../core/formato';
import { Aging, Conta, DRE, PainelCaixa, PainelPagar } from '../core/models';

@Component({
  selector: 'app-painel',
  imports: [FormsModule, RouterLink, BrlPipe, DataBrPipe],
  template: `
    <header class="cabecalho">
      <h1>Painel</h1>
      <input
        type="month"
        [ngModel]="competencia()"
        (ngModelChange)="competencia.set($event)"
        aria-label="Competência"
      />
    </header>

    @if (!ent.id()) {
      <p class="sutil">Cadastre uma entidade em <strong>Entidades</strong> para começar.</p>
    } @else {
      @if (caixa(); as cx) {
        <section class="cartao caixa">
          <div class="caixa-topo">
            <div>
              <h2>Caixa da corretora</h2>
              <p class="sutil">
                Em {{ cx.data_base | dataBr }}: o dinheiro no banco que é realmente da corretora.
              </p>
            </div>
            <div class="caixa-numeros">
              <div class="kpi">
                <span>Descontados os parceiros</span
                ><strong [class.neg]="cx.caixa_antes_vencidas < 0">{{
                  cx.caixa_antes_vencidas | brl
                }}</strong>
              </div>
              <div class="kpi">
                <span>Depois das contas vencidas</span
                ><strong [class.neg]="cx.caixa < 0">{{ cx.caixa | brl }}</strong>
              </div>
            </div>
          </div>
          <table class="conta-caixa">
            <tbody>
              <tr>
                <td>
                  Saldo em banco
                  <small class="sutil"
                    >{{ cx.contas_banco }} conta(s), sem cartão de crédito</small
                  >
                </td>
                <td class="num">{{ cx.saldo_banco | brl }}</td>
              </tr>
              <tr>
                <td>
                  (−) Dos parceiros, ainda não repassado
                  <small class="sutil"
                    >repasses em aberto de comissões que já caíram no banco</small
                  >
                </td>
                <td class="num neg">{{ -cx.parceiros.em_caixa | brl }}</td>
              </tr>
              <tr class="subtotal">
                <td>= Caixa da corretora</td>
                <td class="num" [class.neg]="cx.caixa_antes_vencidas < 0">
                  {{ cx.caixa_antes_vencidas | brl }}
                </td>
              </tr>
              <tr>
                <td>
                  (−) Contas a pagar vencidas
                  <small class="sutil"
                    >{{ cx.contas_vencidas.qtd }} conta(s) em aberto que venceram antes de
                    {{ cx.data_base | dataBr
                    }}@if (+cx.contas_vencidas.de_parceiros > 0) {<span
                        >; as contas de parceiros ({{ cx.contas_vencidas.de_parceiros | brl }}) só
                      entram no que passar dos repasses em aberto, para não contar duas vezes</span
                      >
                    }</small
                  >
                </td>
                <td class="num neg">{{ -cx.contas_vencidas.no_caixa | brl }}</td>
              </tr>
              <tr class="total">
                <td>= Caixa livre depois das contas vencidas</td>
                <td class="num" [class.neg]="cx.caixa < 0">{{ cx.caixa | brl }}</td>
              </tr>
            </tbody>
          </table>
          <p class="sutil nota">
            Não entram no caixa: o a receber ({{ cx.a_receber.total | brl }}), porque ainda não caiu
            no banco, e as contas que ainda vão vencer.
          </p>
        </section>

        <section class="grade-kpi">
          <div class="cartao kpi">
            <span>A receber</span><strong>{{ cx.a_receber.total | brl }}</strong>
            <small class="sutil">extratos que ainda não caíram no banco</small>
          </div>
          <div class="cartao kpi">
            <span>Recebido no mês (comissão bruta)</span
            ><strong>{{ cx.recebido.bruta | brl }}</strong>
            <small class="sutil"
              >líquida {{ cx.recebido.liquida | brl }} · imposto {{ cx.recebido.imposto | brl }} ·
              pelos relatórios de comissão</small
            >
          </div>
          <div class="cartao kpi">
            <span>A pagar a parceiros</span
            ><strong [class.neg]="cx.parceiros.em_aberto > 0">{{
              cx.parceiros.em_aberto | brl
            }}</strong>
            <small class="sutil">em aberto (repasses ainda não pagos)</small>
          </div>
          <div class="cartao kpi">
            <span>Pago a parceiros no mês</span><strong>{{ cx.parceiros.pago_mes | brl }}</strong>
            <small class="sutil">{{ cx.parceiros.pagos_mes_qtd }} repasse(s)</small>
          </div>
        </section>

        <div class="tres-colunas">
          <section class="cartao">
            <h2>A receber</h2>
            <table>
              <tbody>
                @for (e of cx.a_receber.extratos; track e.id) {
                  <tr>
                    <td>{{ e.data | dataBr }}</td>
                    <td>{{ e.seguradora }}</td>
                    <td class="num">{{ e.valor | brl }}</td>
                  </tr>
                }
                @for (t of cx.a_receber.titulos; track t.id) {
                  <tr>
                    <td>{{ t.vencimento | dataBr }}</td>
                    <td>{{ t.descricao }}</td>
                    <td class="num">{{ t.valor | brl }}</td>
                  </tr>
                }
                @if (!cx.a_receber.extratos.length && !cx.a_receber.titulos.length) {
                  <tr>
                    <td class="sutil">Nenhuma comissão esperando crédito no banco.</td>
                  </tr>
                }
              </tbody>
            </table>
            @if (+cx.a_receber.dos_parceiros) {
              <p class="sutil nota">
                Desse valor, {{ cx.a_receber.dos_parceiros | brl }} é dos parceiros: para a
                corretora ficam {{ cx.a_receber.liquido_corretora | brl }}.
              </p>
            }
            @if (cx.a_receber.previsto_mes != null) {
              <p class="sutil nota">
                Previsão de comissões ainda neste mês (estimativa, valor bruto):
                {{ cx.a_receber.previsto_mes | brl }} — ver <a routerLink="/previsao">Previsão</a>.
              </p>
            }
            @if (cx.a_receber.antigos_qtd) {
              <p class="sutil nota">
                Fora do total: {{ cx.a_receber.antigos_qtd }} extrato(s) de antes do extrato
                bancário ({{ cx.inicio_extrato | dataBr }}) sem recebimento marcado,
                {{ cx.a_receber.antigos_valor | brl }}. Não dá para conferir no banco; confira em
                <a routerLink="/extratos">Extratos</a>.
              </p>
            }
          </section>

          <section class="cartao">
            <h2>Recebido no mês por seguradora</h2>
            <table>
              @if (cx.recebido.por_seguradora.length) {
                <thead>
                  <tr>
                    <th>Seguradora</th>
                    <th class="num">Bruta</th>
                    <th class="num">Líquida</th>
                  </tr>
                </thead>
              }
              <tbody>
                @for (s of cx.recebido.por_seguradora; track s.seguradora) {
                  <tr>
                    <td>{{ s.seguradora }} <span class="sutil">({{ s.linhas }})</span></td>
                    <td class="num" [class.neg]="s.bruta < 0">{{ s.bruta | brl }}</td>
                    <td class="num" [class.neg]="s.liquida < 0">{{ s.liquida | brl }}</td>
                  </tr>
                } @empty {
                  <tr>
                    <td class="sutil">Nenhum relatório de comissão no mês.</td>
                  </tr>
                }
                @if (cx.recebido.por_seguradora.length) {
                  <tr class="total">
                    <td>Total ({{ cx.recebido.linhas }} linhas)</td>
                    <td class="num">{{ cx.recebido.bruta | brl }}</td>
                    <td class="num">{{ cx.recebido.liquida | brl }}</td>
                  </tr>
                }
              </tbody>
            </table>
            <p class="sutil nota">
              Mesma soma da tela <a routerLink="/comissoes">Comissões</a>: as linhas dos relatórios
              das seguradoras com data no mês.
              @if (+cx.recebido.ainda_a_receber > 0) {
                Desse total, {{ cx.recebido.ainda_a_receber | brl }} (líquido) ainda não caiu no
                banco e está no a receber.
              }
            </p>
          </section>

          <section class="cartao">
            <h2>Parceiros a repassar</h2>
            <table>
              <tbody>
                @for (p of cx.parceiros.lista; track p.parceiro_id) {
                  <tr>
                    <td>
                      {{ p.nome }}
                      @if (p.desde) {
                        <small class="sutil">desde {{ p.desde | dataBr }}</small>
                      }
                      @if (p.conta_vencida) {
                        <small class="sutil"
                          >conta a pagar vencida: {{ p.conta_vencida | brl }}</small
                        >
                      }
                    </td>
                    <td class="num">{{ p.em_caixa + p.a_receber | brl }}</td>
                  </tr>
                } @empty {
                  <tr>
                    <td class="sutil">Nada a repassar.</td>
                  </tr>
                }
              </tbody>
            </table>
            @if (+cx.parceiros.a_receber) {
              <p class="sutil nota">
                {{ cx.parceiros.a_receber | brl }} é de comissões que ainda não caíram no banco: só
                sai do caixa quando a comissão chegar.
              </p>
            }
            <p class="sutil nota"><a routerLink="/parceiros">Abrir Parceiros</a></p>
          </section>
        </div>
      }

      <section class="grade-kpi">
        <div class="cartao kpi">
          <span>Saldo em contas</span><strong>{{ saldoTotal() | brl }}</strong>
        </div>
        <div class="cartao kpi">
          <span>Resultado do mês</span
          ><strong [class.neg]="+(dre()?.resultado_liquido ?? 0) < 0">{{
            dre()?.resultado_liquido | brl
          }}</strong>
        </div>
        <div class="cartao kpi">
          <span>Margem líquida</span
          ><strong
            >{{ dre()?.margem_liquida_pct ?? '—'
            }}{{ dre()?.margem_liquida_pct != null ? '%' : '' }}</strong
          >
        </div>
        <div class="cartao kpi">
          <span>Sem categoria</span><strong>{{ dre()?.sem_categoria | brl }}</strong>
        </div>
      </section>

      @if (pagar(); as p) {
        <section class="grade-kpi">
          <div class="cartao kpi">
            <span>Vence hoje</span><strong>{{ p.vence_hoje | brl }}</strong>
          </div>
          <div class="cartao kpi">
            <span>Atrasado</span
            ><strong [class.neg]="+p.atrasado > 0">{{ p.atrasado | brl }}</strong>
          </div>
          <div class="cartao kpi">
            <span>Próximos 7 dias</span><strong>{{ p.proximos_dias | brl }}</strong>
          </div>
          <div class="cartao kpi">
            <span>Aberto até o fim do mês</span><strong>{{ p.aberto_ate_fim_mes | brl }}</strong>
          </div>
          <div class="cartao kpi">
            <span>Pago no mês</span><strong>{{ p.pago_no_mes | brl }}</strong>
          </div>
        </section>
        <section class="cartao sem-padding agenda">
          <header class="cabecalho-agenda">
            <h2>Contas a pagar em aberto</h2>
            <label
              >até daqui a
              <input
                type="number"
                min="0"
                class="dias"
                [ngModel]="dias()"
                (ngModelChange)="dias.set(+$event || 0)"
                aria-label="Dias à frente"
              />
              dias</label
            >
          </header>
          <table>
            <tbody>
              @for (t of p.titulos; track t.id) {
                <tr [class.neg]="t.vencimento < hoje">
                  <td>{{ t.vencimento | dataBr }}</td>
                  <td>{{ t.descricao }}</td>
                  <td class="num">{{ t.saldo | brl }}</td>
                </tr>
              } @empty {
                <tr>
                  <td class="sutil">Nada em aberto no período.</td>
                </tr>
              }
            </tbody>
          </table>
        </section>
      }

      <div class="duas-colunas">
        <section class="cartao">
          <h2>DRE gerencial (caixa)</h2>
          @if (dre(); as d) {
            <table>
              <tbody>
                @for (l of d.linhas; track l.rotulo) {
                  <tr [class.subtotal]="!l.grupo">
                    <td>{{ l.rotulo }}</td>
                    <td class="num" [class.neg]="+l.valor < 0">{{ l.valor | brl }}</td>
                  </tr>
                }
                <tr class="total">
                  <td>= Resultado líquido</td>
                  <td class="num">{{ d.resultado_liquido | brl }}</td>
                </tr>
              </tbody>
            </table>
            <p class="sutil">
              Movimentos não operacionais (transferências, aportes, retiradas):
              {{ d.nao_operacional | brl }}
            </p>
          }
        </section>

        <div class="pilha">
          <section class="cartao">
            <h2>Contas</h2>
            <table>
              <tbody>
                @for (c of contas(); track c.id) {
                  <tr>
                    <td>{{ c.nome }}</td>
                    <td class="num" [class.neg]="+c.saldo_atual < 0">{{ c.saldo_atual | brl }}</td>
                  </tr>
                } @empty {
                  <tr>
                    <td class="sutil">Nenhuma conta cadastrada</td>
                  </tr>
                }
              </tbody>
            </table>
          </section>
          @for (a of agings(); track a.tipo) {
            <section class="cartao">
              <h2>{{ a.tipo === 'pagar' ? 'A pagar' : 'A receber' }} por vencimento</h2>
              <table>
                <tbody>
                  @for (f of a.faixas; track f.faixa) {
                    <tr>
                      <td>{{ f.faixa }} ({{ f.quantidade }})</td>
                      <td class="num">{{ f.valor | brl }}</td>
                    </tr>
                  }
                </tbody>
              </table>
            </section>
          }
        </div>
      </div>
    }
  `,
  styles: `
    .grade-kpi {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }
    .kpi {
      display: flex;
      flex-direction: column;
      gap: 4px;
    }
    .kpi span {
      font-size: 0.8rem;
      color: var(--texto-sutil);
    }
    .kpi strong {
      font-size: 1.35rem;
      font-variant-numeric: tabular-nums;
    }
    .agenda {
      margin-bottom: 16px;
      max-height: 360px;
      overflow: auto;
    }
    .cabecalho-agenda {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 0 12px;
    }
    .cabecalho-agenda label {
      flex-direction: row;
      align-items: center;
      gap: 6px;
    }
    .dias {
      width: 70px;
    }
    .caixa {
      margin-bottom: 16px;
    }
    .caixa-topo {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      flex-wrap: wrap;
    }
    .caixa-topo h2 {
      margin-bottom: 2px;
    }
    .caixa-numeros {
      display: flex;
      gap: 24px;
    }
    .conta-caixa {
      margin-top: 8px;
    }
    td small {
      display: block;
      font-size: 0.75rem;
    }
    .kpi small {
      font-size: 0.75rem;
    }
    .nota {
      font-size: 0.8rem;
      margin: 8px 0 0;
    }
    .tres-colunas {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 16px;
      align-items: start;
      margin-bottom: 16px;
    }
    .duas-colunas {
      display: grid;
      grid-template-columns: 3fr 2fr;
      gap: 16px;
      align-items: start;
    }
    .pilha {
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
    .subtotal td {
      font-weight: 600;
      background: var(--fundo-sutil);
    }
    .total td {
      font-weight: 700;
      border-top: 2px solid var(--borda);
    }
    @media (max-width: 900px) {
      .duas-colunas {
        grid-template-columns: 1fr;
      }
    }
  `,
})
export class Painel {
  private api = inject(Api);
  protected ent = inject(EntidadeAtual);
  competencia = signal(new Date().toISOString().slice(0, 7));
  dre = signal<DRE | null>(null);
  contas = signal<Conta[]>([]);
  agings = signal<Aging[]>([]);
  saldoTotal = signal(0);
  pagar = signal<PainelPagar | null>(null);
  caixa = signal<PainelCaixa | null>(null);
  dias = signal(7);
  hoje = new Date().toISOString().slice(0, 10);

  /** Mês atual: hoje. Outro mês: o último dia dele (vence hoje, atrasado e pago no mês passam a ser daquele mês). */
  dataBase(): string {
    const c = this.competencia();
    if (!c || c === this.hoje.slice(0, 7)) return this.hoje;
    const [a, m] = c.split('-').map(Number);
    return `${c}-${String(new Date(a, m, 0).getDate()).padStart(2, '0')}`;
  }

  constructor() {
    effect(() => {
      const eid = this.ent.id();
      const base = this.dataBase();
      this.caixa.set(null);
      if (eid) this.api.painelCaixa(eid, base).subscribe((c) => this.caixa.set(c));
    });
    effect(() => {
      const eid = this.ent.id();
      if (eid)
        this.api.painelPagar(eid, this.dias(), this.dataBase()).subscribe((p) => this.pagar.set(p));
    });
    effect(() => {
      const eid = this.ent.id();
      const [ano, mes] = this.competencia().split('-').map(Number);
      if (!eid || !ano) return;
      forkJoin({
        dre: this.api.dre(eid, ano, mes),
        contas: this.api.contas(eid),
        pagar: this.api.aging(eid, 'pagar', this.dataBase()),
        receber: this.api.aging(eid, 'receber', this.dataBase()),
      }).subscribe((r) => {
        this.dre.set(r.dre);
        this.contas.set(r.contas);
        this.saldoTotal.set(
          r.contas
            .filter((c) => c.tipo !== 'cartao')
            .reduce((s, c) => s + Number(c.saldo_atual), 0),
        );
        // a receber sem nenhuma conta (corretora: o a receber vem dos extratos, no quadro de cima) não aparece
        const temReceber = r.receber.faixas.some((f) => f.quantidade > 0);
        this.agings.set(temReceber ? [r.pagar, r.receber] : [r.pagar]);
      });
    });
  }
}
