import { Component, computed, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { BrlPipe, DataBrPipe } from '../core/formato';
import { CarteiraRecebimentos, ItemCarteira, SituacaoCarteira } from '../core/models';
import { ProjecaoMensal } from './projecao';

const MESES = ['JAN', 'FEV', 'MAR', 'ABR', 'MAI', 'JUN', 'JUL', 'AGO', 'SET', 'OUT', 'NOV', 'DEZ'];

const SITUACOES: { id: SituacaoCarteira; rotulo: string; dica: string }[] = [
  { id: 'QUITADO', rotulo: 'Pago total', dica: 'Recebeu 98% ou mais da comissão prevista' },
  { id: 'PARCIAL', rotulo: 'Pago parcial', dica: 'Já caiu parte da comissão (parcelado)' },
  { id: 'AGUARDANDO', rotulo: 'Aguardando', dica: 'Ainda dentro do prazo normal (até 60 dias)' },
  {
    id: 'ATRASADO',
    rotulo: 'Atrasado',
    dica: 'Mais de 60 dias do início da vigência sem comissão',
  },
  { id: 'ESTORNADO', rotulo: 'Estornado', dica: 'A seguradora estornou o que tinha pago' },
  { id: 'RECORRENTE', rotulo: 'Recorrente', dica: 'Saúde/odonto/vida: comissão mensal' },
  { id: 'CANCELADO', rotulo: 'Cancelado', dica: 'Proposta cancelada no FECHAMENTO' },
];

type Coluna =
  | 'seguradora'
  | 'ramo'
  | 'cliente'
  | 'produtor'
  | 'origem'
  | 'premio'
  | 'comissao_pct'
  | 'com_corretora'
  | 'parceiro'
  | 'situacao'
  | 'primeiro_pagto'
  | 'recebido'
  | 'falta';

const n = (v: number | string | null | undefined) => Number(v ?? 0);

@Component({
  selector: 'app-previsao',
  imports: [FormsModule, BrlPipe, DataBrPipe, ProjecaoMensal],
  template: `
    <header class="cabecalho">
      <div>
        <h1>Previsão de recebimentos</h1>
        <p class="sutil sub">
          Cada proposta do FECHAMENTO comparada com as comissões que já chegaram nos extratos.
        </p>
      </div>
      <div class="periodo">
        <select [ngModel]="mes()" (ngModelChange)="mes.set(+$event)" aria-label="Mês">
          <option [ngValue]="0">Ano todo</option>
          @for (m of meses; track $index) {
            <option [ngValue]="$index + 1">{{ m }}</option>
          }
        </select>
        <select [ngModel]="ano()" (ngModelChange)="ano.set(+$event)" aria-label="Ano">
          @for (a of anos; track a) {
            <option [ngValue]="a">{{ a }}</option>
          }
        </select>
      </div>
    </header>

    <nav class="abas" role="tablist">
      <button role="tab" [class.ativa]="aba() === 'carteira'" (click)="aba.set('carteira')">
        Propostas
      </button>
      <button role="tab" [class.ativa]="aba() === 'vigencias'" (click)="aba.set('vigencias')">
        Vigências
        @if (venc30() > 0) {
          <span class="badge">{{ venc30() }}</span>
        }
      </button>
      <button role="tab" [class.ativa]="aba() === 'projecao'" (click)="aba.set('projecao')">
        Projeção mensal
      </button>
    </nav>

    @if (erro()) {
      <p class="erro">{{ erro() }}</p>
    }

    @if (aba() === 'carteira') {
      <section class="grade-kpi">
        <div class="cartao kpi">
          <span>Comissão prevista</span>
          <strong>{{ kpi().previsto | brl }}</strong>
          <small>{{ kpi().qtd }} proposta(s) · prêmio {{ kpi().premio | brl }}</small>
        </div>
        <div class="cartao kpi">
          <span>Recebido até hoje</span>
          <strong class="pos">{{ kpi().recebido | brl }}</strong>
          <div class="barra" [attr.aria-label]="kpi().pct + '% recebido'">
            <i [style.width.%]="kpi().pct"></i>
          </div>
          <small>{{ kpi().pct }}% do previsto</small>
        </div>
        <div class="cartao kpi">
          <span>Falta receber</span>
          <strong>{{ kpi().falta | brl }}</strong>
          <small>{{ kpi().abertas }} proposta(s) em aberto</small>
        </div>
        <button
          type="button"
          class="cartao kpi alerta"
          [class.ligado]="sit() === 'ATRASADO'"
          (click)="alternarSit('ATRASADO')"
        >
          <span>Atrasado (+60 dias)</span>
          <strong>{{ kpi().atrasado | brl }}</strong>
          <small>{{ cont()['ATRASADO'] || 0 }} proposta(s) sem nenhuma comissão</small>
        </button>
        <button type="button" class="cartao kpi" (click)="aba.set('vigencias')">
          <span>Vigências vencendo (30 dias)</span>
          <strong [class.neg]="venc30() > 0">{{ venc30() }}</strong>
          <small>{{ vencimentos().length }} nos próximos 90 dias</small>
        </button>
      </section>

      <div class="chips" role="group" aria-label="Situação do pagamento">
        <button type="button" class="chip" [class.ligado]="!sit()" (click)="sit.set('')">
          Todas <b>{{ base().length }}</b>
        </button>
        @for (s of situacoes; track s.id) {
          @if (cont()[s.id]) {
            <button
              type="button"
              class="chip s"
              [attr.data-s]="s.id"
              [class.ligado]="sit() === s.id"
              [title]="s.dica"
              (click)="alternarSit(s.id)"
            >
              {{ s.rotulo }} <b>{{ cont()[s.id] }}</b>
            </button>
          }
        }
      </div>

      <div class="paineis">
        <section class="cartao">
          <h2>Falta receber por seguradora</h2>
          @for (g of porSeguradora(); track g.nome) {
            <button
              type="button"
              class="linha-barra"
              [class.ligado]="seg() === g.nome"
              (click)="seg.set(seg() === g.nome ? '' : g.nome)"
            >
              <span class="nome">{{ g.nome }}</span>
              <span class="trilho">
                <i class="rec" [style.width.%]="g.wRec"></i>
                <i class="fal" [style.width.%]="g.wFal"></i>
              </span>
              <span class="valor">{{ g.falta | brl }}</span>
            </button>
          } @empty {
            <p class="sutil">Nada em aberto.</p>
          }
          <p class="legenda"><i class="rec"></i> recebido <i class="fal"></i> falta receber</p>
        </section>
        <section class="cartao">
          <h2>Por produtor</h2>
          @for (g of porProdutor(); track g.nome) {
            <button
              type="button"
              class="linha-barra"
              [class.ligado]="prod() === g.nome"
              (click)="prod.set(prod() === g.nome ? '' : g.nome)"
            >
              <span class="nome">{{ g.nome }}</span>
              <span class="trilho">
                <i class="rec" [style.width.%]="g.wRec"></i>
                <i class="fal" [style.width.%]="g.wFal"></i>
              </span>
              <span class="valor">{{ g.falta | brl }}</span>
            </button>
          }
        </section>
      </div>

      <div class="barra-filtros cartao">
        <label
          >Seguradora
          <select [ngModel]="seg()" (ngModelChange)="seg.set($event)">
            <option value="">Todas</option>
            @for (s of opcoes().seguradoras; track s) {
              <option [value]="s">{{ s }}</option>
            }
          </select>
        </label>
        <label
          >Produtor
          <select [ngModel]="prod()" (ngModelChange)="prod.set($event)">
            <option value="">Todos</option>
            @for (s of opcoes().produtores; track s) {
              <option [value]="s">{{ s }}</option>
            }
          </select>
        </label>
        <label
          >Origem
          <select [ngModel]="orig()" (ngModelChange)="orig.set($event)">
            <option value="">Todas</option>
            @for (s of opcoes().origens; track s) {
              <option [value]="s">{{ s }}</option>
            }
          </select>
        </label>
        <label
          >Ramo
          <select [ngModel]="ramo()" (ngModelChange)="ramo.set($event)">
            <option value="">Todos</option>
            @for (s of opcoes().ramos; track s) {
              <option [value]="s">{{ s }}</option>
            }
          </select>
        </label>
        <label class="largo"
          >Buscar
          <input
            placeholder="Cliente, placa, apólice, parceiro"
            [ngModel]="busca()"
            (ngModelChange)="busca.set($event)"
          />
        </label>
        <label class="check"
          ><input type="checkbox" [ngModel]="soDiv()" (ngModelChange)="soDiv.set($event)" />
          Diferente da planilha ({{ qtdDiv() }})</label
        >
        <button type="button" class="botao" (click)="exportar()">Exportar .xlsx</button>
      </div>

      <section class="cartao sem-padding tabela">
        <table>
          <thead>
            <tr>
              @for (c of colunas; track c[0]) {
                <th
                  [class.num]="c[2]"
                  class="ordenavel"
                  (click)="ordenar(c[0])"
                  [attr.aria-sort]="
                    ordem().col === c[0] ? (ordem().asc ? 'ascending' : 'descending') : null
                  "
                >
                  {{ c[1] }}
                  @if (ordem().col === c[0]) {
                    {{ ordem().asc ? '▲' : '▼' }}
                  }
                </th>
              }
            </tr>
          </thead>
          <tbody>
            @for (i of filtrados(); track i.id) {
              <tr class="clicavel" [class.aberta]="aberto() === i.id" (click)="abrir(i.id)">
                <td>{{ i.seguradora }}</td>
                <td>{{ i.ramo }}</td>
                <td
                  class="cliente"
                  [title]="(i.tipo || '') + (i.descricao ? ' · ' + i.descricao : '')"
                >
                  <strong>{{ i.cliente }}</strong>
                  <div class="sutil pequeno">
                    @if (i.vigencia_fim) {
                      <span class="vig" [attr.data-v]="faixaVig(i.dias_vencer)"
                        >vig. até {{ i.vigencia_fim | dataBr }}</span
                      >
                    }
                  </div>
                </td>
                <td>{{ i.produtor }}</td>
                <td>{{ i.origem }}</td>
                <td class="num">{{ i.premio | brl }}</td>
                <td class="num">{{ pct(i.comissao_pct) }}</td>
                <td class="num">{{ i.com_corretora | brl }}</td>
                <td>{{ i.parceiro }}</td>
                <td>
                  <span class="pill s" [attr.data-s]="i.situacao" [title]="dica(i)">{{
                    rotuloSit(i)
                  }}</span>
                  @if (i.pct !== null && i.situacao !== 'CANCELADO') {
                    <div class="mini" [attr.data-s]="i.situacao">
                      <i [style.width.%]="largura(i.pct)"></i>
                    </div>
                  }
                </td>
                <td>
                  {{ i.primeiro_pagto | dataBr }}
                  @if (i.parcela) {
                    <div class="sutil pequeno">parc. {{ i.parcela }}</div>
                  }
                </td>
                <td class="num pos">
                  {{ i.recebido | brl }}
                  @if (i.divergente) {
                    <div
                      class="div pequeno"
                      [title]="
                        'Na planilha: ' +
                        (i.planilha_recebido ?? 0) +
                        ' · ' +
                        (i.planilha_pago || '')
                      "
                    >
                      ≠ planilha {{ i.planilha_recebido | brl }}
                    </div>
                  }
                </td>
                <td class="num" [class.neg]="i.situacao === 'ATRASADO'">
                  <strong>{{ i.falta | brl }}</strong>
                </td>
              </tr>
              @if (aberto() === i.id) {
                <tr class="detalhe">
                  <td colspan="13">
                    <div class="det">
                      <div>
                        <h3>Comissões recebidas</h3>
                        @if (i.lancamentos.length) {
                          <table>
                            <thead>
                              <tr>
                                <th>Data</th>
                                <th>Extrato</th>
                                <th>Apólice</th>
                                <th>Parcela</th>
                                <th class="num">Bruta</th>
                                <th class="num">Líquida</th>
                              </tr>
                            </thead>
                            <tbody>
                              @for (l of i.lancamentos; track l.id) {
                                <tr>
                                  <td>{{ l.data | dataBr }}</td>
                                  <td>{{ l.extrato }}</td>
                                  <td>{{ l.apolice }}</td>
                                  <td>{{ l.parcela }}</td>
                                  <td class="num" [class.neg]="l.bruta < 0">{{ l.bruta | brl }}</td>
                                  <td class="num">{{ l.liquida | brl }}</td>
                                </tr>
                              }
                            </tbody>
                          </table>
                        } @else {
                          <p class="sutil">
                            Nenhuma comissão encontrada nos extratos
                            @if (i.dias_sem_pagar !== null) {
                              ({{ i.dias_sem_pagar }} dias desde o início da vigência)
                            }
                            .
                          </p>
                        }
                      </div>
                      <dl>
                        <dt>Aba / e-mail</dt>
                        <dd>{{ i.aba }} · {{ i.data_email | dataBr }}</dd>
                        <dt>Vigência</dt>
                        <dd>{{ i.vigencia_inicio | dataBr }} a {{ i.vigencia_fim | dataBr }}</dd>
                        <dt>Com. bruta prevista</dt>
                        <dd>{{ i.com_bruta | brl }} (recebida {{ i.recebido_bruto | brl }})</dd>
                        <dt>Emissão</dt>
                        <dd>{{ i.emissao || '—' }}</dd>
                        <dt>Na planilha</dt>
                        <dd>
                          {{ i.planilha_pago || '—' }} · 1º pagto
                          {{ i.planilha_primeiro_pagto | dataBr }} · recebido
                          {{ i.planilha_recebido | brl }}
                        </dd>
                      </dl>
                    </div>
                  </td>
                </tr>
              }
            } @empty {
              <tr>
                <td colspan="13" class="sutil">
                  {{ carregando() ? 'Carregando…' : 'Nenhuma proposta no período/filtro.' }}
                </td>
              </tr>
            }
          </tbody>
          @if (filtrados().length) {
            <tfoot>
              <tr>
                <td colspan="5">
                  <strong>{{ filtrados().length }}</strong> proposta(s)
                </td>
                <td class="num">{{ tot().premio | brl }}</td>
                <td></td>
                <td class="num">{{ tot().previsto | brl }}</td>
                <td colspan="3"></td>
                <td class="num">{{ tot().recebido | brl }}</td>
                <td class="num">
                  <strong>{{ tot().falta | brl }}</strong>
                </td>
              </tr>
            </tfoot>
          }
        </table>
      </section>
    }

    @if (aba() === 'vigencias') {
      <section class="grade-kpi">
        @for (f of faixas; track f.id) {
          <div class="cartao kpi vigk" [attr.data-v]="f.id">
            <span>{{ f.rotulo }}</span>
            <strong>{{ porFaixa()[f.id].qtd }}</strong>
            <small>prêmio {{ porFaixa()[f.id].premio | brl }}</small>
          </div>
        }
      </section>
      <p class="sutil">
        Apólices com fim de vigência entre 30 dias atrás e 90 dias à frente que
        <strong>ainda não têm renovação</strong> no FECHAMENTO (mesmo cliente e ramo, em qualquer
        seguradora). Independe do mês escolhido.
      </p>
      <section class="cartao sem-padding tabela">
        <table>
          <thead>
            <tr>
              <th>Fim da vigência</th>
              <th>Seguradora</th>
              <th>Ramo</th>
              <th>Cliente</th>
              <th>Produtor</th>
              <th>Parceiro(a)</th>
              <th class="num">Prêmio líquido</th>
              <th class="num">Com. corretora</th>
            </tr>
          </thead>
          <tbody>
            @for (v of vencFiltrados(); track v.id) {
              <tr>
                <td>
                  <span class="vig forte" [attr.data-v]="faixaVig(v.dias_vencer)">
                    {{ v.vigencia_fim | dataBr }}
                  </span>
                  <div class="sutil pequeno">{{ textoDias(v.dias_vencer) }}</div>
                </td>
                <td>{{ v.seguradora }}</td>
                <td>{{ v.ramo }}</td>
                <td>
                  <strong>{{ v.cliente }}</strong>
                  @if (v.descricao) {
                    <div class="sutil pequeno">{{ v.descricao }}</div>
                  }
                </td>
                <td>{{ v.produtor }}</td>
                <td>{{ v.parceiro }}</td>
                <td class="num">{{ v.premio | brl }}</td>
                <td class="num">{{ v.com_corretora | brl }}</td>
              </tr>
            } @empty {
              <tr>
                <td colspan="8" class="sutil">Nenhuma vigência vencendo sem renovação.</td>
              </tr>
            }
          </tbody>
        </table>
      </section>
    }

    @if (aba() === 'projecao') {
      <p class="sutil">
        Quanto deve entrar por mês: parcelas restantes, recorrentes (saúde/odonto/vida) e propostas
        ainda sem comissão.
      </p>
      <app-projecao />
    }
  `,
  styles: `
    :host {
      --ok: #15803d;
      --ok-bg: rgba(22, 163, 74, 0.14);
      --parc: #a16207;
      --parc-bg: rgba(234, 179, 8, 0.2);
      --agu: #1d4ed8;
      --agu-bg: rgba(59, 130, 246, 0.14);
      --atr: #b91c1c;
      --atr-bg: rgba(239, 68, 68, 0.15);
      --est: #7e22ce;
      --est-bg: rgba(168, 85, 247, 0.15);
      --rec: #0f766e;
      --rec-bg: rgba(20, 184, 166, 0.15);
      --can: #6b7280;
      --can-bg: rgba(107, 114, 128, 0.15);
    }
    @media (prefers-color-scheme: dark) {
      :host {
        --ok: #4ade80;
        --parc: #facc15;
        --agu: #93c5fd;
        --atr: #fca5a5;
        --est: #d8b4fe;
        --rec: #5eead4;
        --can: #9ca3af;
      }
    }
    .cabecalho {
      display: flex;
      justify-content: space-between;
      align-items: end;
      gap: 12px;
      flex-wrap: wrap;
    }
    .sub {
      margin: 2px 0 0;
    }
    .periodo {
      display: flex;
      gap: 8px;
    }
    .abas {
      display: flex;
      gap: 4px;
      border-bottom: 1px solid var(--borda);
      margin: 12px 0 16px;
    }
    .abas button {
      background: none;
      border: 0;
      border-bottom: 3px solid transparent;
      padding: 8px 14px;
      font: inherit;
      color: var(--texto-sutil);
      cursor: pointer;
    }
    .abas button.ativa {
      color: var(--texto);
      border-bottom-color: var(--primaria);
      font-weight: 600;
    }
    .badge {
      background: var(--atr);
      color: #fff;
      border-radius: 99px;
      padding: 0 7px;
      font-size: 0.72rem;
      margin-left: 4px;
    }
    .grade-kpi {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 12px;
    }
    .kpi {
      display: flex;
      flex-direction: column;
      gap: 4px;
      text-align: left;
      font: inherit;
      color: inherit;
    }
    button.kpi {
      cursor: pointer;
    }
    .kpi span,
    .kpi small {
      font-size: 0.8rem;
      color: var(--texto-sutil);
    }
    .kpi strong {
      font-size: 1.35rem;
      font-variant-numeric: tabular-nums;
    }
    .kpi.alerta strong {
      color: var(--atr);
    }
    .kpi.ligado {
      outline: 2px solid var(--atr);
    }
    .pos {
      color: var(--ok);
    }
    .neg {
      color: var(--negativo);
    }
    .barra {
      height: 6px;
      border-radius: 99px;
      background: var(--fundo-sutil);
      overflow: hidden;
    }
    .barra i {
      display: block;
      height: 100%;
      background: var(--ok);
    }
    .chips {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-bottom: 12px;
    }
    .chip {
      border: 1px solid var(--borda);
      background: var(--cartao);
      color: var(--texto);
      border-radius: 99px;
      padding: 4px 12px;
      font: inherit;
      font-size: 0.85rem;
      cursor: pointer;
    }
    .chip.ligado {
      outline: 2px solid currentColor;
    }
    .s[data-s='QUITADO'] {
      background: var(--ok-bg);
      color: var(--ok);
    }
    .s[data-s='PARCIAL'] {
      background: var(--parc-bg);
      color: var(--parc);
    }
    .s[data-s='AGUARDANDO'] {
      background: var(--agu-bg);
      color: var(--agu);
    }
    .s[data-s='ATRASADO'] {
      background: var(--atr-bg);
      color: var(--atr);
    }
    .s[data-s='ESTORNADO'] {
      background: var(--est-bg);
      color: var(--est);
    }
    .s[data-s='RECORRENTE'] {
      background: var(--rec-bg);
      color: var(--rec);
    }
    .s[data-s='CANCELADO'] {
      background: var(--can-bg);
      color: var(--can);
      text-decoration: line-through;
    }
    .s {
      border-color: transparent;
    }
    .pill {
      display: inline-block;
      border-radius: 99px;
      padding: 1px 7px;
      font-size: 0.68rem;
      font-weight: 600;
      white-space: nowrap;
    }
    .mini {
      height: 4px;
      border-radius: 99px;
      background: var(--fundo-sutil);
      margin-top: 4px;
      width: 70px;
      overflow: hidden;
    }
    .mini i {
      display: block;
      height: 100%;
      background: var(--parc);
    }
    .mini[data-s='QUITADO'] i {
      background: var(--ok);
    }
    .mini[data-s='ESTORNADO'] i {
      background: var(--est);
    }
    .paineis {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
      margin-bottom: 12px;
    }
    .paineis h2 {
      font-size: 0.9rem;
      margin: 0 0 8px;
    }
    .linha-barra {
      display: grid;
      grid-template-columns: 110px 1fr 110px;
      gap: 8px;
      align-items: center;
      width: 100%;
      background: none;
      border: 0;
      padding: 3px 4px;
      border-radius: 6px;
      font: inherit;
      font-size: 0.82rem;
      color: inherit;
      cursor: pointer;
      text-align: left;
    }
    .linha-barra:hover,
    .linha-barra.ligado {
      background: var(--fundo-sutil);
    }
    .linha-barra .nome {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .linha-barra .valor {
      text-align: right;
      font-variant-numeric: tabular-nums;
    }
    .trilho {
      display: flex;
      height: 10px;
      border-radius: 99px;
      background: var(--fundo-sutil);
      overflow: hidden;
    }
    .trilho i,
    .legenda i {
      display: inline-block;
      height: 100%;
    }
    i.rec {
      background: var(--ok);
    }
    i.fal {
      background: var(--parc);
    }
    .legenda {
      font-size: 0.75rem;
      color: var(--texto-sutil);
      margin: 8px 0 0;
    }
    .legenda i {
      width: 10px;
      height: 10px;
      border-radius: 3px;
      vertical-align: middle;
      margin-left: 8px;
    }
    .barra-filtros {
      display: flex;
      flex-wrap: wrap;
      gap: 8px 12px;
      align-items: end;
      padding: 8px 16px;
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
    .barra-filtros .check {
      flex-direction: row;
      align-items: center;
      gap: 6px;
    }
    .botao {
      padding: 8px 12px;
      border-radius: 8px;
      border: 0;
      background: var(--primaria);
      color: var(--primaria-texto);
      font-weight: 600;
      cursor: pointer;
    }
    .tabela {
      overflow-x: auto;
      margin-bottom: 16px;
    }
    .tabela > table {
      font-size: 0.76rem;
    }
    .tabela > table > * > tr > th,
    .tabela > table > * > tr > td {
      padding: 5px 5px;
    }
    .tabela > table > tbody > tr > td.num {
      white-space: nowrap;
    }
    thead th {
      position: sticky;
      top: 0;
      background: var(--cartao);
      z-index: 1;
    }
    .ordenavel {
      cursor: pointer;
      white-space: normal;
      font-size: 0.7rem;
      line-height: 1.2;
      user-select: none;
    }
    .clicavel {
      cursor: pointer;
    }
    .clicavel:hover td,
    .aberta td {
      background: var(--fundo-sutil);
    }
    .cliente {
      min-width: 140px;
      max-width: 175px;
    }
    .cliente .sutil {
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .pequeno {
      font-size: 0.75rem;
    }
    .div {
      color: var(--parc);
      white-space: nowrap;
    }
    .vig[data-v='vencida'],
    .vig[data-v='30'] {
      color: var(--atr);
      font-weight: 600;
    }
    .vig[data-v='60'] {
      color: #c2410c;
      font-weight: 600;
    }
    .vig[data-v='90'] {
      color: var(--parc);
    }
    .vig.forte {
      font-weight: 700;
    }
    .vigk[data-v='vencida'] strong,
    .vigk[data-v='30'] strong {
      color: var(--atr);
    }
    .vigk[data-v='60'] strong {
      color: #c2410c;
    }
    .vigk[data-v='90'] strong {
      color: var(--parc);
    }
    .detalhe > td {
      background: var(--fundo-sutil);
      padding: 12px 16px;
    }
    .det {
      display: grid;
      grid-template-columns: minmax(0, 2fr) minmax(0, 1fr);
      gap: 16px;
    }
    .det h3 {
      font-size: 0.85rem;
      margin: 0 0 6px;
    }
    .det dl {
      display: grid;
      grid-template-columns: auto 1fr;
      gap: 4px 10px;
      margin: 0;
      font-size: 0.82rem;
    }
    .det dt {
      color: var(--texto-sutil);
    }
    .det dd {
      margin: 0;
    }
    /* FALTA RECEBER sempre visível em telas estreitas */
    .tabela > table > * > tr > :nth-child(13) {
      position: sticky;
      right: 0;
      background: var(--cartao);
      box-shadow: -6px 0 6px -6px rgba(0, 0, 0, 0.25);
    }
    tfoot td {
      font-weight: 600;
      border-top: 2px solid var(--borda);
    }
    @media (max-width: 900px) {
      .paineis,
      .det {
        grid-template-columns: 1fr;
      }
    }
  `,
})
export class PrevisaoRecebimentos {
  private api = inject(Api);
  private ent = inject(EntidadeAtual);
  readonly meses = MESES;
  readonly situacoes = SITUACOES;
  readonly anos = (() => {
    const a = new Date().getFullYear();
    return [a + 1, a, a - 1, a - 2];
  })();
  readonly colunas: [Coluna, string, boolean][] = [
    ['seguradora', 'Seguradora', false],
    ['ramo', 'Ramo', false],
    ['cliente', 'Cliente', false],
    ['produtor', 'Produtor', false],
    ['origem', 'Origem', false],
    ['premio', 'Prêmio Líquido', true],
    ['comissao_pct', 'Comissão', true],
    ['com_corretora', 'Com. Corretora', true],
    ['parceiro', 'Parceiro(a)', false],
    ['situacao', 'PAGO', false],
    ['primeiro_pagto', '1º PAGTO', false],
    ['recebido', 'RECEBIDO', true],
    ['falta', 'FALTA RECEBER', true],
  ];
  readonly faixas = [
    { id: 'vencida', rotulo: 'Vencidas sem renovação' },
    { id: '30', rotulo: 'Vencem em até 30 dias' },
    { id: '60', rotulo: 'Em 31 a 60 dias' },
    { id: '90', rotulo: 'Em 61 a 90 dias' },
  ];

  aba = signal<'carteira' | 'vigencias' | 'projecao'>('carteira');
  ano = signal(new Date().getFullYear());
  mes = signal(new Date().getMonth() + 1);
  itens = signal<ItemCarteira[]>([]);
  vencimentos = signal<ItemCarteira[]>([]);
  carregando = signal(false);
  erro = signal('');
  sit = signal<SituacaoCarteira | ''>('');
  seg = signal('');
  prod = signal('');
  orig = signal('');
  ramo = signal('');
  busca = signal('');
  soDiv = signal(false);
  aberto = signal<number | null>(null);
  ordem = signal<{ col: Coluna | null; asc: boolean }>({ col: null, asc: true });

  opcoes = computed(() => {
    const u = (f: (i: ItemCarteira) => string | null) =>
      [
        ...new Set(
          this.itens()
            .map(f)
            .filter((x): x is string => !!x),
        ),
      ].sort();
    return {
      seguradoras: u((i) => i.seguradora),
      produtores: u((i) => i.produtor),
      origens: u((i) => i.origem),
      ramos: u((i) => i.ramo),
    };
  });

  /** Filtros sem a situação: base dos chips e dos painéis. */
  base = computed(() => {
    const b = this.busca().trim().toUpperCase();
    return this.itens().filter(
      (i) =>
        (!this.seg() || i.seguradora === this.seg()) &&
        (!this.prod() || i.produtor === this.prod()) &&
        (!this.orig() || i.origem === this.orig()) &&
        (!this.ramo() || i.ramo === this.ramo()) &&
        (!this.soDiv() || i.divergente) &&
        (!b ||
          [i.cliente, i.descricao, i.parceiro, ...i.lancamentos.map((l) => l.apolice)].some((t) =>
            (t ?? '').toUpperCase().includes(b),
          )),
    );
  });

  filtrados = computed(() => {
    const l = this.base().filter((i) => !this.sit() || i.situacao === this.sit());
    const { col, asc } = this.ordem();
    if (!col) return l;
    const v = (i: ItemCarteira) => (col === 'situacao' ? (i.pct ?? -1) : i[col]);
    return [...l].sort((a, b) => {
      const x = v(a),
        y = v(b);
      const r =
        typeof x === 'number' || typeof y === 'number' || !isNaN(Number(x))
          ? n(x as number) - n(y as number)
          : String(x ?? '').localeCompare(String(y ?? ''));
      return asc ? r : -r;
    });
  });

  cont = computed(() => {
    const c: Record<string, number> = {};
    for (const i of this.base()) c[i.situacao] = (c[i.situacao] ?? 0) + 1;
    return c;
  });

  qtdDiv = computed(() => this.itens().filter((i) => i.divergente).length);

  private somar(l: ItemCarteira[]) {
    const ativos = l.filter((i) => i.situacao !== 'CANCELADO');
    return {
      qtd: l.length,
      premio: ativos.reduce((s, i) => s + n(i.premio), 0),
      previsto: ativos.reduce((s, i) => s + n(i.com_corretora), 0),
      recebido: l.reduce((s, i) => s + n(i.recebido), 0),
      falta: l.reduce((s, i) => s + n(i.falta), 0),
    };
  }

  kpi = computed(() => {
    const l = this.base();
    const t = this.somar(l);
    return {
      ...t,
      pct: t.previsto ? Math.min(100, Math.round((t.recebido / t.previsto) * 100)) : 0,
      abertas: l.filter((i) => n(i.falta) > 0).length,
      atrasado: l.filter((i) => i.situacao === 'ATRASADO').reduce((s, i) => s + n(i.falta), 0),
    };
  });

  tot = computed(() => this.somar(this.filtrados()));

  private agrupar(f: (i: ItemCarteira) => string | null) {
    const g = new Map<string, { rec: number; falta: number }>();
    for (const i of this.base()) {
      if (i.situacao === 'CANCELADO') continue;
      const k = f(i) || '(sem)';
      const x = g.get(k) ?? { rec: 0, falta: 0 };
      x.rec += n(i.recebido);
      x.falta += n(i.falta);
      g.set(k, x);
    }
    const l = [...g.entries()].sort((a, b) => b[1].falta - a[1].falta).slice(0, 8);
    const max = Math.max(1, ...l.map(([, x]) => x.rec + x.falta));
    return l.map(([nome, x]) => ({
      nome,
      falta: x.falta,
      wRec: (x.rec / max) * 100,
      wFal: (x.falta / max) * 100,
    }));
  }

  porSeguradora = computed(() => this.agrupar((i) => i.seguradora));
  porProdutor = computed(() => this.agrupar((i) => i.produtor));

  vencFiltrados = computed(() =>
    this.vencimentos().filter(
      (v) =>
        (!this.seg() || v.seguradora === this.seg()) &&
        (!this.prod() || v.produtor === this.prod()),
    ),
  );
  venc30 = computed(() => this.vencimentos().filter((v) => n(v.dias_vencer) <= 30).length);
  porFaixa = computed(() => {
    const r: Record<string, { qtd: number; premio: number }> = {};
    for (const f of this.faixas) r[f.id] = { qtd: 0, premio: 0 };
    for (const v of this.vencFiltrados()) {
      const f = this.faixaVig(v.dias_vencer);
      if (!f || !r[f]) continue;
      r[f].qtd++;
      r[f].premio += n(v.premio);
    }
    return r;
  });

  private cache = new Map<string, CarteiraRecebimentos>();

  constructor() {
    effect(() => {
      const eid = this.ent.id();
      const ano = this.ano();
      const mes = this.mes();
      if (!eid) return;
      const chave = `${eid}-${ano}-${mes}`;
      const guardado = this.cache.get(chave);
      if (guardado) {
        // mês já visto: mostra na hora e atualiza por trás
        this.itens.set(guardado.itens);
        this.vencimentos.set(guardado.vencimentos);
      } else this.carregando.set(true);
      this.api.carteira(eid, ano, mes || null).subscribe({
        next: (c) => {
          this.cache.set(chave, c);
          if (chave !== `${this.ent.id()}-${this.ano()}-${this.mes()}`) return; // trocou de mês no meio
          this.itens.set(c.itens);
          this.vencimentos.set(c.vencimentos);
          this.carregando.set(false);
          this.erro.set('');
        },
        error: (e) => {
          this.erro.set(mensagemErro(e));
          this.carregando.set(false);
        },
      });
    });
  }

  alternarSit(s: SituacaoCarteira) {
    this.sit.set(this.sit() === s ? '' : s);
  }

  ordenar(c: Coluna) {
    const o = this.ordem();
    this.ordem.set(o.col === c ? { col: o.asc ? c : null, asc: !o.asc } : { col: c, asc: true });
  }

  abrir(id: number) {
    this.aberto.set(this.aberto() === id ? null : id);
  }

  pct(v: number | null) {
    return v === null
      ? '—'
      : `${(n(v) * 100).toLocaleString('pt-BR', { maximumFractionDigits: 2 })}%`;
  }

  largura(p: number | null) {
    return Math.max(0, Math.min(100, n(p) * 100));
  }

  rotuloSit(i: ItemCarteira) {
    switch (i.situacao) {
      case 'QUITADO':
        return 'PAGO';
      case 'PARCIAL':
        return `PARCIAL ${Math.round(n(i.pct) * 100)}%`;
      case 'ATRASADO':
        return `ATRASADO ${i.dias_sem_pagar}d`;
      default:
        return i.situacao;
    }
  }

  dica(i: ItemCarteira) {
    const s = SITUACOES.find((x) => x.id === i.situacao)?.dica ?? '';
    return i.ultimo_pagto
      ? `${s} · último pagamento ${i.ultimo_pagto.split('-').reverse().join('/')}`
      : s;
  }

  faixaVig(d: number | null) {
    if (d === null) return '';
    if (d < 0) return 'vencida';
    if (d <= 30) return '30';
    if (d <= 60) return '60';
    if (d <= 90) return '90';
    return '';
  }

  textoDias(d: number | null) {
    if (d === null) return '';
    if (d < 0) return `venceu há ${-d} dia(s)`;
    if (d === 0) return 'vence hoje';
    return `em ${d} dia(s)`;
  }

  exportar() {
    const eid = this.ent.id();
    if (!eid) return;
    this.api
      .exportarCarteira(
        eid,
        this.ano(),
        this.mes() || null,
        this.filtrados().map((i) => i.id),
      )
      .subscribe((b) => {
        const url = URL.createObjectURL(b);
        const a = document.createElement('a');
        a.href = url;
        a.download = `previsao-${this.ano()}-${this.mes() || 'ano'}.xlsx`;
        a.click();
        URL.revokeObjectURL(url);
      });
  }
}
