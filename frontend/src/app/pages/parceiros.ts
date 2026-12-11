import { HttpClient } from '@angular/common/http';
import { Component, computed, effect, inject, signal } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { BrlPipe, dataBr, hojeIso } from '../core/formato';
import { Perfil } from '../core/perfil';

interface RegraTipo {
  apelido: string;
  pct: number;
  encargos: number;
  repassa: boolean;
}
interface CartaoParceiro {
  id: number;
  nome: string;
  ativo: boolean;
  pct: number;
  encargos: number;
  repassa: boolean;
  regras: RegraTipo[];
  apelidos: string[];
  pix: string | null;
  observacao: string | null;
  a_pagar: number;
  pendentes: number;
  proximo_mes: number;
  proximo_linhas: number;
  atrasado: number;
  pendente_desde: string | null;
  pago_mes: number;
  pago_ano: number;
  ultimo_pagamento: string | null;
  clientes: number;
  linhas: number;
  indicacoes_ano: number;
  registro_ano: number;
  aguardando: number;
}
interface Acordo {
  id: number;
  tipo: 'indicacao' | 'mensal';
  grupo: string | null;
  cota: string | null;
  cliente: string | null;
  valor: string;
  inicio: string;
  meses: number | null;
  condicao: string;
  parcela_n: number;
  pagos: number[];
  origem: string;
  observacao: string | null;
  ativo: boolean;
  pago: number;
  pendente: number;
  aguardando: number;
  parcelas: number;
  finalizado: boolean;
}
interface Painel {
  totais: {
    a_pagar: number;
    pago_mes: number;
    pago_ano: number;
    atrasado: number;
    aguardando: number;
    proximo_mes: number;
  };
  parceiros: CartaoParceiro[];
  inicio_regras: string;
  parceiros_desde: string | null;
}
interface Achado {
  id: number | null;
  data: string;
  cliente: string | null;
  seguradora: string | null;
  ramo: string | null;
  parcela: string | null;
  bruta: string;
  valor: string | null;
  situacao: string;
  pago_em: string | null;
  parceiro: string | null;
  observacao: string | null;
  fonte: 'repasse' | 'base';
}
interface Repasse {
  id: number;
  data: string;
  seguradora: string | null;
  ramo: string | null;
  cliente: string | null;
  parcela: string | null;
  tipo: string;
  bruta: string;
  pct: string | null;
  valor: string;
  manual: boolean;
  situacao: 'pendente' | 'quitado' | 'sem_repasse' | 'aguardando';
  pago_em: string | null;
  observacao: string | null;
  origem: string;
  titulo_id: number | null;
  pago_auto: boolean;
}
interface Sobra {
  titulo_id: number;
  parceiro: string;
  descricao: string;
  data: string;
  pago: number;
  sem_repasse: number;
  dica?: string | null;
}
interface MesExtrato {
  mes: number;
  total: number;
  pendente: number;
  pago: number;
  bruta: number;
  clientes: { cliente: string; total: number; linhas: Repasse[] }[];
}
interface Extrato {
  ano: number;
  meses: MesExtrato[];
  anteriores_pendentes: Repasse[];
  acordos: Acordo[];
}
interface SemCadastro {
  texto: string;
  linhas: number;
  bruta: number;
  sugestao: number | null;
}

interface AcordoForm {
  id: number | null;
  tipo: 'indicacao' | 'mensal';
  grupo: string;
  cota: string;
  cliente: string;
  valor: number;
  inicio: string;
  meses: number | null;
  condicao: string;
  parcela_n: number;
  pagos: number[];
  observacao: string;
  ativo: boolean;
}

const MESES = [
  'Janeiro',
  'Fevereiro',
  'Março',
  'Abril',
  'Maio',
  'Junho',
  'Julho',
  'Agosto',
  'Setembro',
  'Outubro',
  'Novembro',
  'Dezembro',
];
const SITUACAO: Record<string, string> = {
  pendente: 'Pendente',
  quitado: 'Pago',
  sem_repasse: 'Só registro',
  aguardando: 'Aguardando condição',
  historico: 'Histórico da base',
};
const TIPO: Record<string, string> = {
  comissao: '',
  consorcio: 'Consórcio',
  avulso: 'Avulso',
  indicacao: 'Indicação (fixo)',
  mensal: 'Mensal fixo',
};
const CONDICAO: Record<string, string> = {
  imediato: 'na contratação',
  mes_seguinte: 'no mês seguinte à contratação',
  apos_parcela: 'após a parcela recebida',
  calendario: 'todo mês',
  por_parcela: 'a cada parcela recebida do grupo/cota',
};
export type Formula = 'pct' | 'trust' | 'outra';
export function formulaDe(pctTela: number, encTela: number): Formula {
  if (!encTela) return 'pct';
  return pctTela === 50 && encTela === 15 ? 'trust' : 'outra';
}

export function textoRegra(pct: number, repassa = true, encargos = 0): string {
  const p = Math.round(Number(pct) * 1000) / 10;
  const e = Math.round(Number(encargos || 0) * 1000) / 10;
  if (!repassa) return 'só acompanha (não repassa)';
  return e ? `(comissão bruta − ${e}%) × ${p}%` : `${p}% da comissão bruta`;
}

@Component({
  selector: 'app-parceiros',
  imports: [FormsModule, BrlPipe, NgTemplateOutlet, RouterLink],
  template: `
    <header class="cabecalho">
      <h1>Comissões dos parceiros</h1>
      @if (perfil.admin()) {
        <div class="acoes">
          <button type="button" class="botao" (click)="sincronizar()" [disabled]="ocupado()">
            Atualizar da base
          </button>
          <label class="botao arquivo"
            >Importar planilha PARCEIROS
            <input type="file" accept=".xlsx" hidden (change)="importar($event)" />
          </label>
        </div>
      }
    </header>
    @if (msg()) {
      <p class="ok" role="status">{{ msg() }}</p>
    }
    @if (erro()) {
      <p class="erro" role="alert">{{ erro() }}</p>
    }

    @if (painel(); as p) {
      <p class="sutil pequeno">
        Os repasses vêm da Base de comissões (coluna Parceiro). A planilha PARCEIROS é o histórico: até a última
        linha de cada parceiro vale o que ela diz (pago / pendente); depois disso, toda comissão da base gera repasse.
        Parceiro sem histórico: a partir de <strong>{{ data(p.inicio_regras) }}</strong>.
        @if (p.parceiros_desde) {
          Contas a pagar abatem repasses a partir de <strong>{{ data(p.parceiros_desde) }}</strong>.
        }
        Contas das produtoras (Fabiana, Giovanna) ficam em Comissão das produtoras.
      </p>
      <section class="cartao busca">
        <input
          type="search"
          placeholder="Buscar no histórico: cliente, parceiro ou seguradora…"
          [ngModel]="q()"
          (ngModelChange)="buscar($event)"
          aria-label="Buscar no histórico"
        />
        @if (q().trim().length >= 2) {
          @if (achados().length) {
            <div class="tabela-rolagem">
              <table>
                <thead>
                  <tr>
                    <th>Extrato</th>
                    <th>Cliente</th>
                    <th>Parceiro</th>
                    <th>Seguradora · ramo</th>
                    <th class="num">Comissão</th>
                    <th class="num">Parceiro</th>
                    <th>Situação</th>
                  </tr>
                </thead>
                <tbody>
                  @for (a of achados(); track $index) {
                    <tr>
                      <td>{{ data(a.data) }}</td>
                      <td>
                        <strong>{{ a.cliente }}</strong>
                        @if (a.parcela) {
                          <span class="chip">{{ a.parcela }}</span>
                        }
                        @if (a.observacao) {
                          <div class="obs pequeno">{{ a.observacao }}</div>
                        }
                      </td>
                      <td>{{ a.parceiro }}</td>
                      <td class="pequeno">{{ a.seguradora }} · {{ a.ramo }}</td>
                      <td class="num">{{ a.bruta | brl }}</td>
                      <td class="num">{{ a.valor == null ? '—' : (a.valor | brl) }}</td>
                      <td>
                        <span class="situ" [attr.data-s]="a.situacao">{{ situacao[a.situacao] }}</span>
                        @if (a.pago_em) {
                          <div class="pequeno sutil">{{ data(a.pago_em) }}</div>
                        }
                      </td>
                    </tr>
                  }
                </tbody>
              </table>
            </div>
          } @else {
            <p class="sutil pequeno">Nada encontrado.</p>
          }
        }
      </section>
      <section class="numeros">
        <div class="numero destaque">
          <span>A pagar</span><strong>{{ p.totais.a_pagar | brl }}</strong>
        </div>
        @if (p.totais.proximo_mes) {
          <div class="numero" title="Comissões deste mês de quem recebe no mês seguinte">
            <span>Para o próximo mês</span><strong>{{ p.totais.proximo_mes | brl }}</strong>
          </div>
        }
        <div class="numero" [class.alerta]="p.totais.atrasado > 0">
          <span>Pendente há mais de 30 dias</span><strong>{{ p.totais.atrasado | brl }}</strong>
        </div>
        <div class="numero"><span>Pago neste mês</span><strong>{{ p.totais.pago_mes | brl }}</strong></div>
        <div class="numero"><span>Pago no ano</span><strong>{{ p.totais.pago_ano | brl }}</strong></div>
        @if (p.totais.aguardando) {
          <div class="numero" title="Acordos fixos esperando a condição (ex.: 2ª parcela do consórcio)">
            <span>Aguardando condição</span><strong>{{ p.totais.aguardando | brl }}</strong>
          </div>
        }
      </section>

      @if (sobras().length && perfil.admin()) {
        <section class="cartao aviso">
          <h2>Pagamentos sem repasse correspondente</h2>
          <p class="sutil pequeno">
            Contas a pagar já pagas ao parceiro com valor maior que os repasses pendentes dele até a data.
            Confira se falta comissão na base ou se foi adiantamento.
          </p>
          <ul class="sem-cad">
            @for (x of sobras(); track x.titulo_id) {
              <li>
                <strong>{{ x.parceiro }}</strong>
                <span>{{ x.descricao }} · {{ data(x.data) }} · pago {{ x.pago | brl }}</span>
                <span class="pend-txt">{{ x.sem_repasse | brl }} sem repasse</span>
                @if (x.dica) {
                  <span class="sutil pequeno">{{ x.dica }}</span>
                }
                @if (x.sem_repasse < x.pago) {
                  <button type="button" class="botao" title="Parte da conta já quitou comissões; o restante foi pago a mais que a planilha registra"
                    (click)="registrarSobra(x)">Registrar diferença de pagamento</button>
                } @else {
                  <button type="button" class="botao" title="Ex.: a seguradora pagou à corretora a parte do parceiro e ela só repassou; adiantamento"
                    (click)="registrarSobra(x)">Pago fora da base</button>
                }
              </li>
            }
          </ul>
        </section>
      }

      @if (semCadastro().length && perfil.admin()) {
        <section class="cartao aviso">
          <h2>Parceiros na base sem cadastro</h2>
          <p class="sutil pequeno">
            Essas comissões têm parceiro preenchido, mas o nome não bate com nenhum cadastro. Cadastre
            ou diga de quem é o apelido.
          </p>
          <ul class="sem-cad">
            @for (s of semCadastro(); track s.texto) {
              <li>
                <strong>{{ s.texto }}</strong>
                <span class="sutil">{{ s.linhas }} linha(s) · {{ s.bruta | brl }} de comissão</span>
                <button type="button" class="botao" (click)="cadastrar(s.texto)">Cadastrar</button>
                <button
                  type="button"
                  class="botao"
                  title="Indicação sem comissão: aparece, mas não gera valor a pagar"
                  (click)="cadastrar(s.texto, false)"
                >
                  Só registro
                </button>
                @if (s.sugestao && nomeDe(s.sugestao); as n) {
                  <button type="button" class="primario" (click)="apelidoDe(s.texto, '' + s.sugestao)">É {{ n }}</button>
                }
                <select
                  aria-label="É apelido de"
                  (change)="apelidoDe(s.texto, $any($event.target).value)"
                >
                  <option value="">É o mesmo que…</option>
                  @for (c of p.parceiros; track c.id) {
                    <option [value]="c.id">{{ c.nome }}{{ c.id === s.sugestao ? ' (provável)' : '' }}</option>
                  }
                </select>
              </li>
            }
          </ul>
        </section>
      }

      @if (!p.parceiros.length) {
        <section class="cartao">
          <p>Nenhum parceiro cadastrado.</p>
          <p class="sutil pequeno">
            Importe a planilha PARCEIROS (traz o histórico e descobre a regra de cada um) ou crie os
            parceiros a partir da base de comissões.
          </p>
          @if (perfil.admin()) {
            <button type="button" class="primario" (click)="criarDaBase()">
              Criar parceiros a partir da base
            </button>
          }
        </section>
      }

      <div class="filtro-cartoes">
        <label class="chk"><input type="checkbox" [(ngModel)]="verInativos" /> Mostrar inativos</label>
      </div>
      <section class="grade">
        @for (c of visiveis(); track c.id) {
          <button
            type="button"
            class="parceiro"
            [class.sel]="c.id === sel()"
            [class.inativo]="!c.ativo"
            (click)="abrir(c.id)"
          >
            <span class="nome">{{ c.nome }}</span>
            <span class="regra">{{ regra(c) }}</span>
            @if (c.repassa) {
              <span class="valor" [class.zero]="!c.a_pagar" [class.credito]="c.a_pagar < 0">{{ c.a_pagar | brl }}</span>
              <span class="rotulo"
                >{{ c.a_pagar < 0 ? 'a descontar (estornos)' : 'a pagar' }} · {{ c.pendentes }} linha(s)</span
              >
              @if (c.proximo_mes) {
                <span class="rotulo"
                  >+ {{ c.proximo_mes | brl }} deste mês ({{ c.proximo_linhas }}), paga no mês seguinte</span
                >
              }
              @if (c.aguardando) {
                <span class="rotulo">+ {{ c.aguardando | brl }} aguardando condição</span>
              }
            } @else {
              <span class="registro">Só registro · sem conta a pagar</span>
              <span class="valor zero">{{ c.indicacoes_ano }} indicação(ões)</span>
              <span class="rotulo">{{ c.registro_ano | brl }} de comissão no ano</span>
            }
            @if (c.atrasado > 0) {
              <span class="selo">{{ c.atrasado | brl }} há mais de 30 dias</span>
            }
            <span class="rodape">
              Pago no ano {{ c.pago_ano | brl }}
              @if (c.ultimo_pagamento) {
                · último {{ data(c.ultimo_pagamento) }}
              }
            </span>
          </button>
        }
      </section>
    }

    @if (atual(); as c) {
      <section class="cartao detalhe">
        <div class="det-cab">
          <div>
            <h2>{{ c.nome }}</h2>
            <p class="sutil pequeno">
              {{ regra(c) }}
              @for (r of c.regras; track r.apelido) {
                · {{ r.apelido }}: {{ textoRegra(r.pct, r.repassa, r.encargos) }}
              }
              @if (c.pix) {
                · Pix {{ c.pix }}
              }
            </p>
          </div>
          <nav class="abas">
            @for (t of abas; track t) {
              <button type="button" [class.ativa]="aba() === t" (click)="aba.set(t)">{{ t }}</button>
            }
          </nav>
        </div>

        @switch (aba()) {
          @case ('Extrato') {
            <div class="barra">
              <label
                >Ano
                <select [ngModel]="ano()" (ngModelChange)="ano.set(+$event)">
                  @for (a of anos; track a) {
                    <option [value]="a">{{ a }}</option>
                  }
                </select>
              </label>
              <label class="chk"><input type="checkbox" [(ngModel)]="soPendentes" /> Só pendentes</label>
            </div>

            @if (ext(); as e) {
              <div class="linha-tempo" aria-label="Repasses por mês">
                @for (m of tempo(); track m.mes) {
                  <a class="mes-barra" [href]="'#m' + m.mes" (click)="irPara($event, m.mes)">
                    <span class="barras">
                      <span class="b-pago" [style.height.%]="altura(m.pago)"></span>
                      <span class="b-pend" [style.height.%]="altura(m.pendente)"></span>
                    </span>
                    <span class="m-nome">{{ nomes[m.mes - 1].slice(0, 3) }}</span>
                  </a>
                }
              </div>
              <p class="legenda pequeno">
                <span class="ponto pago"></span> pago <span class="ponto pend"></span> pendente
              </p>

              @if (e.anteriores_pendentes.length) {
                <h3 class="mes-tit">Pendentes de anos anteriores</h3>
                <ng-container
                  *ngTemplateOutlet="tabela; context: { $implicit: [{ cliente: '', total: 0, linhas: e.anteriores_pendentes }] }"
                />
              }
              @for (m of e.meses; track m.mes) {
                @if (!soPendentes || m.pendente) {
                  <h3 class="mes-tit" [id]="'m' + m.mes">
                    {{ nomes[m.mes - 1] }}
                    <span class="sutil">
                      · {{ (c.repassa ? m.total : m.bruta) | brl }} ·
                      @if (m.pendente) {
                        <span class="pend-txt">{{ m.pendente | brl }} pendente</span>
                      } @else if (!c.repassa) {
                        só registro
                      } @else {
                        tudo pago
                      }
                    </span>
                  </h3>
                  <div class="tabela-rolagem">
                    <table>
                      <thead>
                        <tr>
                          <th class="sel-col">
                            @if (perfil.admin()) {
                              <input
                                type="checkbox"
                                aria-label="Selecionar pendentes do mês"
                                (change)="marcarMes(m, $any($event.target).checked)"
                              />
                            }
                          </th>
                          <th>Extrato</th>
                          <th>Cliente</th>
                          <th>Seguradora · ramo</th>
                          <th class="num">Comissão</th>
                          <th class="num">Parceiro</th>
                          <th>Situação</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        @for (g of m.clientes; track g.cliente) {
                          @for (r of g.linhas; track r.id; let primeiro = $first) {
                            @if (!soPendentes || r.situacao === 'pendente' || r.situacao === 'aguardando') {
                              <tr [class.grupo]="primeiro" [class.apagada]="r.situacao === 'sem_repasse'">
                                <td class="sel-col">
                                  @if (perfil.admin() && (r.situacao === 'pendente' || r.situacao === 'aguardando')) {
                                    <input
                                      type="checkbox"
                                      [checked]="marcados().has(r.id)"
                                      (change)="alternar(r.id)"
                                      aria-label="Selecionar"
                                    />
                                  }
                                </td>
                                <td>{{ data(r.data) }}</td>
                                <td>
                                  @if (primeiro || soPendentes) {
                                    <strong>{{ r.cliente }}</strong>
                                  } @else {
                                    <span class="sutil">〃</span>
                                  }
                                  @if (r.parcela || tipo[r.tipo]) {
                                    <div class="pequeno">
                                      @if (r.parcela) {
                                        <span class="chip" title="Parcela que está sendo paga">{{ r.parcela }}</span>
                                      }
                                      @if (tipo[r.tipo]) {
                                        <span class="chip">{{ tipo[r.tipo] }}</span>
                                      }
                                    </div>
                                  }
                                  @if (r.observacao) {
                                    <div class="obs pequeno">{{ r.observacao }}</div>
                                  }
                                </td>
                                <td class="pequeno">{{ r.seguradora }} · {{ r.ramo }}</td>
                                <td class="num">{{ r.bruta | brl }}</td>
                                <td class="num" [title]="r.manual ? 'valor ajustado à mão / da planilha' : ''">
                                  <strong>{{ r.valor | brl }}</strong>
                                  @if (r.manual) {
                                    <span class="sutil">*</span>
                                  }
                                </td>
                                <td>
                                  <span class="situ" [attr.data-s]="r.situacao">{{ situacao[r.situacao] }}</span>
                                  @if (r.pago_em) {
                                    <div class="pequeno sutil">{{ data(r.pago_em) }}</div>
                                  }
                                  @if (r.titulo_id) {
                                    <a class="pequeno" routerLink="/titulos/pagar">pela conta a pagar</a>
                                  }
                                </td>
                                <td class="acoes-linha">
                                  @if (perfil.admin() && !r.titulo_id) {
                                    @if (r.situacao === 'quitado') {
                                      <button type="button" class="link" (click)="reabrir(r)">Reabrir</button>
                                    } @else {
                                      <button type="button" class="link" (click)="ajustar(r)">Ajustar</button>
                                      <button type="button" class="link" (click)="semRepasse(r)">
                                        {{ r.situacao === 'sem_repasse' ? 'Repassar' : 'Sem repasse' }}
                                      </button>
                                    }
                                  }
                                </td>
                              </tr>
                            }
                          }
                        }
                      </tbody>
                    </table>
                  </div>
                }
              } @empty {
                <p class="sutil">Nenhum repasse em {{ ano() }}.</p>
              }

              @if (perfil.admin()) {
                <details class="avulso">
                  <summary>Lançamento avulso (consórcio, acerto)</summary>
                  <div class="form-linha">
                    <label>Data <input type="date" [(ngModel)]="av.data" /></label>
                    <label>Cliente <input [(ngModel)]="av.cliente" /></label>
                    <label>Valor <input type="number" step="0.01" [(ngModel)]="av.valor" /></label>
                    <label
                      >Tipo
                      <select [(ngModel)]="av.tipo">
                        <option value="consorcio">Consórcio</option>
                        <option value="avulso">Acerto</option>
                      </select>
                    </label>
                    <label>Observação <input [(ngModel)]="av.observacao" /></label>
                    <button type="button" class="primario" (click)="lancarAvulso(c.id)">Lançar</button>
                  </div>
                </details>
              }
            }
          }
          @case ('Acordos fixos') {
            <p class="sutil pequeno">
              Valor fixo combinado com o parceiro, além (ou no lugar) da %: por indicação (ex.: R$ 250 por
              cota de consórcio) ou mensal. Com grupo/cota, o sistema acompanha as parcelas do consórcio na
              base e a % daquela cota deixa de ser calculada para esse parceiro.
            </p>
            <div class="rolagem">
              <table>
                <thead>
                  <tr>
                    <th>Tipo</th>
                    <th>Grupo/cota · cliente</th>
                    <th class="num">Valor</th>
                    <th>Quando paga</th>
                    <th class="num">Pago</th>
                    <th class="num">A pagar</th>
                    <th class="num">Aguardando</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  @for (a of ext()?.acordos ?? []; track a.id) {
                    <tr [class.apagada]="!a.ativo">
                      <td>
                        {{ a.tipo === 'indicacao' ? 'Por indicação' : 'Mensal' }}
                        <div>
                          <span class="situ" [attr.data-s]="a.finalizado ? 'quitado' : 'pendente'">{{
                            a.finalizado ? 'Quitado' : 'Em aberto'
                          }}</span>
                        </div>
                      </td>
                      <td>
                        @if (a.grupo) {
                          <span class="chip">{{ a.grupo }}/{{ a.cota }}</span>
                        }
                        {{ a.cliente }}
                        @if (a.observacao) {
                          <div class="obs pequeno">{{ a.observacao }}</div>
                        }
                      </td>
                      <td class="num">
                        <strong>{{ a.valor | brl }}</strong>{{ a.tipo === 'mensal' ? '/mês' : '' }}
                      </td>
                      <td class="pequeno">
                        {{ textoCondicao(a) }}
                        @if (a.origem === 'planilha') {
                          <div class="sutil">da planilha</div>
                        }
                        @if (a.origem === 'base') {
                          <div class="sutil">da base (grupo/cota)</div>
                        }
                      </td>
                      <td class="num">{{ a.pago | brl }}</td>
                      <td class="num">{{ a.pendente | brl }}</td>
                      <td class="num">{{ a.aguardando | brl }}</td>
                      <td class="acoes-linha">
                        @if (perfil.admin()) {
                          <button type="button" class="link" (click)="editarAcordo(a)">Editar</button>
                          <button type="button" class="link" (click)="apagarAcordo(a)">Apagar</button>
                        }
                      </td>
                    </tr>
                  } @empty {
                    <tr>
                      <td colspan="8" class="sutil">Nenhum acordo fixo.</td>
                    </tr>
                  }
                </tbody>
              </table>
            </div>
            @if (perfil.admin()) {
              @if (acForm(); as a) {
                <div class="form">
                  <h3>{{ a.id ? 'Editar acordo' : 'Novo acordo' }}</h3>
                  <div class="form-linha">
                    <label
                      >Tipo
                      <select [(ngModel)]="a.tipo" (ngModelChange)="a.condicao = $event === 'mensal' ? 'por_parcela' : 'apos_parcela'">
                        <option value="indicacao">Por indicação (uma vez)</option>
                        <option value="mensal">Mensal</option>
                      </select>
                    </label>
                    <label>Grupo <input class="curto" [(ngModel)]="a.grupo" placeholder="I0572" /></label>
                    <label>Cota <input class="curto" [(ngModel)]="a.cota" placeholder="136" /></label>
                    <label>Cliente <input [(ngModel)]="a.cliente" placeholder="(vem da base pelo grupo/cota)" /></label>
                  </div>
                  <div class="form-linha">
                    <label>Valor (R$) <input type="number" step="0.01" [(ngModel)]="a.valor" /></label>
                    <label
                      >{{ a.tipo === 'mensal' ? '1º mês' : 'Contratação' }}
                      <input type="date" [(ngModel)]="a.inicio"
                    /></label>
                    <label
                      >Quando paga
                      <select [(ngModel)]="a.condicao">
                        @if (a.tipo === 'indicacao') {
                          <option value="apos_parcela">Após a parcela recebida</option>
                          <option value="mes_seguinte">No mês seguinte à contratação</option>
                          <option value="imediato">Na contratação</option>
                        } @else {
                          <option value="por_parcela">A cada parcela recebida (grupo/cota)</option>
                          <option value="calendario">Todo mês</option>
                        }
                      </select>
                    </label>
                    @if (a.condicao === 'apos_parcela') {
                      <label>Nº da parcela <input type="number" class="curto" min="1" [(ngModel)]="a.parcela_n" /></label>
                    }
                    @if (a.tipo === 'mensal') {
                      <label>Meses (vazio = sem fim) <input type="number" class="curto" min="1" [(ngModel)]="a.meses" /></label>
                    }
                  </div>
                  <label>Observação <input [(ngModel)]="a.observacao" /></label>
                  <label class="check"><input type="checkbox" [(ngModel)]="a.ativo" /> Ativo</label>
                  <div class="form-linha">
                    <button type="button" class="primario" (click)="salvarAcordo(c.id)">Salvar acordo</button>
                    <button type="button" class="botao" (click)="acForm.set(null)">Cancelar</button>
                  </div>
                  <p class="sutil pequeno">
                    Enquanto a condição não acontece, o valor fica "Aguardando condição" (não entra no a pagar).
                    Cada cota é um acordo: duas cotas = dois acordos.
                  </p>
                </div>
              } @else {
                <button type="button" class="primario" (click)="novoAcordo()">+ Acordo fixo</button>
              }
            }
          }
          @case ('Cadastro') {
            @if (form(); as f) {
              <div class="form">
                <label>Nome <input [(ngModel)]="f.nome" [disabled]="!perfil.admin()" /></label>
                <label
                  >Outros nomes na base (vírgula)
                  <input
                    [ngModel]="f.apelidos.join(', ')"
                    (ngModelChange)="f.apelidos = lista($event)"
                    [disabled]="!perfil.admin()"
                /></label>
                <div class="form-linha">
                  <label
                    >Fórmula
                    <select
                      [ngModel]="formula(f.pctTela, f.encTela)"
                      (ngModelChange)="usarFormula(f, $event)"
                      [disabled]="!perfil.admin()"
                    >
                      <option value="pct">% da comissão bruta</option>
                      <option value="trust">(C.Bruta − 15%) / 2</option>
                      <option value="outra">(C.Bruta − desconto%) × %</option>
                    </select>
                  </label>
                  @if (formula(f.pctTela, f.encTela) !== 'trust') {
                    <label
                      >% do parceiro
                      <input type="number" step="1" [(ngModel)]="f.pctTela" [disabled]="!perfil.admin()"
                    /></label>
                  }
                  @if (formula(f.pctTela, f.encTela) === 'outra') {
                    <label
                      >Desconto antes da %
                      <input type="number" step="1" [(ngModel)]="f.encTela" [disabled]="!perfil.admin()"
                    /></label>
                  }
                  <label class="check"
                    ><input type="checkbox" [(ngModel)]="f.repassa" [disabled]="!perfil.admin()" />
                    A corretora paga comissão a ele</label
                  >
                </div>
                @if (!f.repassa) {
                  <p class="sutil pequeno">
                    Só registro: as indicações aparecem aqui (para agradecer/acompanhar), mas nada fica a
                    pagar e nenhuma conta a pagar é abatida.
                  </p>
                }
                <p class="sutil pequeno">
                  Ex.: comissão de R$ 1.000,00 →
                  {{ exemplo(f.pctTela, f.repassa, f.encTela) | brl }} para o parceiro ({{
                    textoRegra(f.pctTela / 100, f.repassa, f.encTela / 100)
                  }}).
                </p>
                <h3>Regras por tipo (opcional)</h3>
                <p class="sutil pequeno">
                  Quando o nome na base traz o tipo (ex.: TRUST SCC, TRUST CCC), vale a regra da linha.
                </p>
                <table>
                  <thead>
                    <tr>
                      <th>Nome na base</th>
                      <th>Fórmula</th>
                      <th>%</th>
                      <th>Desconto antes %</th>
                      <th>Repassa</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    @for (r of f.regras; track $index) {
                      <tr>
                        <td><input [(ngModel)]="r.apelido" [disabled]="!perfil.admin()" /></td>
                        <td>
                          <select
                            [ngModel]="formula(r.pctTela, r.encTela)"
                            (ngModelChange)="usarFormula(r, $event)"
                            [disabled]="!perfil.admin()"
                          >
                            <option value="pct">% da bruta</option>
                            <option value="trust">(C.Bruta − 15%) / 2</option>
                            <option value="outra">Outra</option>
                          </select>
                        </td>
                        <td><input type="number" class="curto" [(ngModel)]="r.pctTela" [disabled]="!perfil.admin()" /></td>
                        <td><input type="number" class="curto" [(ngModel)]="r.encTela" [disabled]="!perfil.admin()" /></td>
                        <td><input type="checkbox" [(ngModel)]="r.repassa" [disabled]="!perfil.admin()" /></td>
                        <td>
                          @if (perfil.admin()) {
                            <button type="button" class="link" (click)="f.regras.splice($index, 1)">Tirar</button>
                          }
                        </td>
                      </tr>
                    }
                  </tbody>
                </table>
                @if (perfil.admin()) {
                  <button type="button" class="link" (click)="f.regras.push({ apelido: '', pctTela: f.pctTela, encTela: f.encTela, repassa: true })">
                    + Regra por tipo
                  </button>
                }
                <label>Chave Pix <input [(ngModel)]="f.pix" [disabled]="!perfil.admin()" /></label>
                <label>Observação <input [(ngModel)]="f.observacao" [disabled]="!perfil.admin()" /></label>
                <label class="check"
                  ><input type="checkbox" [(ngModel)]="f.ativo" [disabled]="!perfil.admin()" /> Ativo</label
                >
                @if (perfil.admin()) {
                  <div class="form-linha">
                    <button type="button" class="primario" (click)="salvar(c.id)">Salvar</button>
                    <button type="button" class="botao perigo" (click)="apagar(c.id)">Apagar</button>
                  </div>
                  <p class="sutil pequeno">
                    Ao salvar, os repasses pendentes são recalculados. Os já pagos não mudam.
                  </p>
                }
              </div>
            }
          }
        }
      </section>
    }

    @if (marcados().size && perfil.admin()) {
      <div class="barra-pagar" role="region" aria-label="Pagar selecionados">
        <span
          ><strong>{{ marcados().size }}</strong> selecionado(s) · <strong>{{ somaMarcados() | brl }}</strong></span
        >
        <label>Pago em <input type="date" [(ngModel)]="pagoEm" /></label>
        <button type="button" class="primario" (click)="pagar()">Marcar como pago</button>
        <button type="button" class="link" (click)="limpar()">Limpar</button>
      </div>
    }

    <ng-template #tabela let-grupos>
      <div class="tabela-rolagem">
        <table>
          <tbody>
            @for (g of grupos; track $index) {
              @for (r of g.linhas; track r.id) {
                <tr>
                  <td class="sel-col">
                    @if (perfil.admin()) {
                      <input type="checkbox" [checked]="marcados().has(r.id)" (change)="alternar(r.id)" aria-label="Selecionar" />
                    }
                  </td>
                  <td>{{ data(r.data) }}</td>
                  <td><strong>{{ r.cliente }}</strong></td>
                  <td class="pequeno">{{ r.seguradora }} · {{ r.ramo }}</td>
                  <td class="num">{{ r.bruta | brl }}</td>
                  <td class="num"><strong>{{ r.valor | brl }}</strong></td>
                  <td><span class="situ" data-s="pendente">Pendente</span></td>
                </tr>
              }
            }
          </tbody>
        </table>
      </div>
    </ng-template>
  `,
  styles: `
    .chk {
      display: inline-flex;
      flex-direction: row;
      align-items: center;
      gap: 6px;
    }
    .arquivo {
      border: 1px solid var(--borda);
      border-radius: 6px;
      padding: 6px 12px;
      cursor: pointer;
      background: var(--cartao);
    }
    .registro {
      align-self: flex-start;
      background: var(--fundo-sutil);
      border-radius: 10px;
      padding: 1px 8px;
      font-size: 0.75rem;
      margin-top: 6px;
    }
    .valor.credito {
      color: var(--negativo);
    }
    .busca input {
      width: 100%;
    }
    .busca table {
      margin-top: 8px;
    }
    .numeros {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 10px;
      margin: 8px 0 14px;
    }
    .numero {
      background: var(--cartao);
      border: 1px solid var(--borda);
      border-radius: 10px;
      padding: 10px 14px;
      display: flex;
      flex-direction: column;
      gap: 2px;
    }
    .numero span {
      color: var(--texto-sutil);
      font-size: 0.85rem;
    }
    .numero strong {
      font-size: 1.35rem;
      font-variant-numeric: tabular-nums;
    }
    .numero.destaque strong {
      color: var(--primaria);
    }
    .numero.alerta strong {
      color: var(--negativo);
    }
    .aviso {
      border-left: 4px solid #d4a017;
    }
    .sem-cad {
      list-style: none;
      padding: 0;
      margin: 0;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .sem-cad li {
      display: flex;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
    }
    .filtro-cartoes {
      display: flex;
      justify-content: flex-end;
      font-size: 0.85rem;
      margin-bottom: 6px;
    }
    .grade {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
      gap: 10px;
      margin-bottom: 16px;
    }
    .parceiro {
      text-align: left;
      background: var(--cartao);
      color: var(--texto);
      border: 1px solid var(--borda);
      border-radius: 10px;
      padding: 12px 14px;
      display: flex;
      flex-direction: column;
      gap: 2px;
      cursor: pointer;
      font: inherit;
    }
    .parceiro:hover {
      border-color: var(--primaria);
    }
    .parceiro.sel {
      border-color: var(--primaria);
      box-shadow: 0 0 0 2px color-mix(in srgb, var(--primaria) 30%, transparent);
    }
    .parceiro.inativo {
      opacity: 0.55;
    }
    .nome {
      font-weight: 700;
    }
    .regra,
    .rotulo,
    .rodape {
      color: var(--texto-sutil);
      font-size: 0.8rem;
    }
    .valor {
      font-size: 1.3rem;
      font-weight: 700;
      margin-top: 6px;
      font-variant-numeric: tabular-nums;
    }
    .valor.zero {
      color: var(--texto-sutil);
      font-weight: 500;
    }
    .selo {
      align-self: flex-start;
      background: color-mix(in srgb, var(--negativo) 14%, transparent);
      color: var(--negativo);
      border-radius: 10px;
      padding: 1px 8px;
      font-size: 0.75rem;
      margin-top: 4px;
    }
    .rodape {
      margin-top: 6px;
    }
    .det-cab {
      display: flex;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      align-items: flex-start;
    }
    .det-cab h2 {
      margin: 0;
    }
    .abas {
      display: flex;
      gap: 6px;
    }
    .abas button {
      border: 1px solid var(--borda);
      background: var(--cartao);
      color: var(--texto);
      border-radius: 16px;
      padding: 4px 12px;
      cursor: pointer;
    }
    .abas .ativa {
      background: var(--primaria);
      color: var(--primaria-texto);
    }
    .barra {
      display: flex;
      gap: 16px;
      align-items: center;
      margin: 10px 0;
      flex-wrap: wrap;
    }
    .linha-tempo {
      display: grid;
      grid-template-columns: repeat(12, 1fr);
      gap: 4px;
      align-items: end;
      height: 90px;
      padding: 6px 0;
    }
    .mes-barra {
      display: flex;
      flex-direction: column;
      align-items: center;
      height: 100%;
      text-decoration: none;
      color: var(--texto-sutil);
    }
    .barras {
      flex: 1;
      width: 70%;
      max-width: 34px;
      display: flex;
      flex-direction: column-reverse;
    }
    .b-pago {
      background: #2e8b57;
      border-radius: 0 0 3px 3px;
    }
    .b-pend {
      background: #d4a017;
      border-radius: 3px 3px 0 0;
    }
    .m-nome {
      font-size: 0.7rem;
      margin-top: 2px;
    }
    .legenda {
      color: var(--texto-sutil);
      margin: 0 0 8px;
    }
    .ponto {
      display: inline-block;
      width: 9px;
      height: 9px;
      border-radius: 2px;
      margin: 0 3px 0 8px;
    }
    .ponto.pago {
      background: #2e8b57;
    }
    .ponto.pend {
      background: #d4a017;
    }
    .mes-tit {
      margin: 18px 0 6px;
      font-size: 1rem;
    }
    .pend-txt {
      color: #b7791f;
      font-weight: 600;
    }
    .tabela-rolagem {
      overflow-x: auto;
    }
    table {
      width: 100%;
      border-collapse: collapse;
    }
    th,
    td {
      padding: 5px 6px;
      border-bottom: 1px solid var(--borda);
      vertical-align: top;
    }
    th {
      text-align: left;
      font-size: 0.8rem;
      color: var(--texto-sutil);
    }
    tr.grupo td {
      border-top: 1px solid var(--borda);
    }
    tr.apagada td {
      opacity: 0.5;
    }
    .num {
      text-align: right;
      font-variant-numeric: tabular-nums;
      white-space: nowrap;
    }
    .sel-col {
      width: 26px;
    }
    .chip {
      display: inline-block;
      margin-left: 6px;
      padding: 0 6px;
      border-radius: 8px;
      background: var(--fundo-sutil);
      font-size: 0.72rem;
      color: var(--texto-sutil);
    }
    .obs {
      color: var(--texto-sutil);
      font-style: italic;
    }
    .situ {
      display: inline-block;
      padding: 1px 8px;
      border-radius: 10px;
      font-size: 0.75rem;
      font-weight: 600;
    }
    .situ[data-s='quitado'] {
      background: color-mix(in srgb, #2e8b57 18%, transparent);
      color: #2e8b57;
    }
    .situ[data-s='pendente'] {
      background: color-mix(in srgb, #d4a017 22%, transparent);
      color: #b7791f;
    }
    .situ[data-s='aguardando'] {
      background: color-mix(in srgb, #3b82c4 18%, transparent);
      color: #2b6cb0;
    }
    .situ[data-s='sem_repasse'] {
      background: var(--fundo-sutil);
      color: var(--texto-sutil);
    }
    .acoes-linha {
      white-space: nowrap;
    }
    .link {
      background: none;
      border: none;
      color: var(--primaria);
      cursor: pointer;
      padding: 0 4px;
      font: inherit;
      font-size: 0.85rem;
    }
    .avulso {
      margin-top: 16px;
    }
    .form {
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-width: 720px;
      margin-top: 10px;
    }
    .form label {
      display: flex;
      flex-direction: column;
      gap: 3px;
    }
    .form label.check {
      flex-direction: row;
      align-items: center;
      gap: 6px;
    }
    .form-linha {
      display: flex;
      gap: 12px;
      align-items: end;
      flex-wrap: wrap;
      margin-top: 8px;
    }
    .form-linha label {
      display: flex;
      flex-direction: column;
      gap: 3px;
    }
    .curto {
      width: 80px;
    }
    .perigo {
      color: var(--negativo);
    }
    .barra-pagar {
      position: sticky;
      bottom: 0;
      display: flex;
      gap: 14px;
      align-items: center;
      flex-wrap: wrap;
      background: var(--cartao);
      border: 1px solid var(--primaria);
      border-radius: 10px;
      padding: 10px 14px;
      margin-top: 10px;
      box-shadow: 0 -4px 14px rgb(0 0 0 / 12%);
    }
    .ok {
      color: #15803d;
    }
  `,
})
export class Parceiros {
  private http = inject(HttpClient);
  private ent = inject(EntidadeAtual);
  protected perfil = inject(Perfil);
  protected nomes = MESES;
  protected situacao = SITUACAO;
  protected tipo = TIPO;
  protected textoRegra = textoRegra;
  protected abas = ['Extrato', 'Acordos fixos', 'Cadastro'];
  protected condicao = CONDICAO;
  protected formula = formulaDe;
  protected acForm = signal<AcordoForm | null>(null);
  protected aba = signal('Extrato');
  protected anos = [new Date().getFullYear() + 1, new Date().getFullYear(), new Date().getFullYear() - 1, new Date().getFullYear() - 2];
  protected ano = signal(new Date().getFullYear());
  protected painel = signal<Painel | null>(null);
  protected semCadastro = signal<SemCadastro[]>([]);
  protected sobras = signal<Sobra[]>([]);
  protected sel = signal<number | null>(null);
  protected ext = signal<Extrato | null>(null);
  protected marcados = signal(new Set<number>());
  protected msg = signal('');
  protected erro = signal('');
  protected ocupado = signal(false);
  protected q = signal('');
  protected achados = signal<Achado[]>([]);
  private tBusca?: ReturnType<typeof setTimeout>;
  protected soPendentes = false;
  protected verInativos = false;
  protected pagoEm = hojeIso();
  protected av = { data: hojeIso(), cliente: '', valor: null as number | null, tipo: 'avulso', observacao: '' };
  protected form = signal<{
    nome: string;
    apelidos: string[];
    pctTela: number;
    encTela: number;
    repassa: boolean;
    regras: { apelido: string; pctTela: number; encTela: number; repassa: boolean }[];
    pix: string;
    observacao: string;
    ativo: boolean;
  } | null>(null);

  protected atual = computed(() => this.painel()?.parceiros.find((p) => p.id === this.sel()) ?? null);
  protected tempo = computed(() => {
    const ms = this.ext()?.meses ?? [];
    return Array.from({ length: 12 }, (_, i) => ms.find((m) => m.mes === i + 1) ?? { mes: i + 1, pago: 0, pendente: 0 });
  });
  private maxMes = computed(() => Math.max(1, ...this.tempo().map((m) => m.pago + m.pendente)));
  protected somaMarcados = computed(() => {
    const ids = this.marcados();
    const todas = [
      ...(this.ext()?.meses.flatMap((m) => m.clientes.flatMap((g) => g.linhas)) ?? []),
      ...(this.ext()?.anteriores_pendentes ?? []),
    ];
    return todas.filter((r) => ids.has(r.id)).reduce((s, r) => s + Number(r.valor), 0);
  });

  constructor() {
    effect(() => {
      if (this.ent.id()) this.carregar(true);
    });
    effect(() => {
      const id = this.sel();
      const ano = this.ano();
      if (id) this.carregarExtrato(id, ano);
    });
  }

  private url(resto = '') {
    return `/api/entidades/${this.ent.id()}/parceiros${resto}`;
  }

  protected visiveis() {
    return (this.painel()?.parceiros ?? []).filter((p) => p.ativo || this.verInativos);
  }

  protected registrarSobra(x: Sobra) {
    const obs = prompt(
      `${x.parceiro}: ${x.descricao}\nO que foi esse pagamento? (fica no extrato do parceiro como pago)`,
      x.sem_repasse < x.pago
        ? 'Diferença de pagamento: pago a mais que as comissões registradas na planilha'
        : 'Seguradora pagou à corretora a parte do parceiro; repassado',
    );
    if (obs === null) return;
    this.http.post(this.url(`/sobras/${x.titulo_id}`), { observacao: obs }).subscribe({
      next: () => {
        this.sobras.set(this.sobras().filter((s) => s.titulo_id !== x.titulo_id));
        this.feito('Registrado no extrato do parceiro.');
        this.recarregar();
      },
      error: (e) => this.falhou(e),
    });
  }

  protected nomeDe(id: number) {
    return this.painel()?.parceiros.find((c) => c.id === id)?.nome ?? '';
  }

  protected regra(c: CartaoParceiro) {
    return textoRegra(c.pct, c.repassa, c.encargos);
  }

  protected data(iso: string | null) {
    return dataBr(iso);
  }

  protected altura(v: number) {
    return (v / this.maxMes()) * 100;
  }

  protected exemplo(pct: number, repassa: boolean, enc = 0) {
    return repassa ? Math.round(1000 * (1 - (enc || 0) / 100) * ((pct || 0) / 100) * 100) / 100 : 0;
  }

  protected lista(t: string) {
    return t
      .split(',')
      .map((x) => x.trim())
      .filter(Boolean);
  }

  private feito(m: string) {
    this.msg.set(m);
    this.erro.set('');
  }

  private falhou(e: unknown) {
    this.erro.set(mensagemErro(e));
    this.msg.set('');
    this.ocupado.set(false);
  }

  carregar(sincronizar = false) {
    const ler = () =>
      this.http.get<Painel>(this.url()).subscribe({
        next: (p) => {
          this.painel.set(p);
          if (!this.sel() && p.parceiros.length) this.abrir(p.parceiros[0].id);
          else this.preencherForm();
        },
        error: (e) => this.falhou(e),
      });
    if (sincronizar && this.perfil.admin()) {
      this.http.post<{ sem_cadastro: SemCadastro[]; pagamentos: { sobras: Sobra[] } }>(this.url('/sincronizar'), {}).subscribe({
        next: (r) => {
          this.semCadastro.set(r.sem_cadastro);
          this.sobras.set(r.pagamentos.sobras);
          ler();
        },
        error: () => ler(),
      });
    } else ler();
  }

  private carregarExtrato(id: number, ano: number) {
    this.http.get<Extrato>(this.url(`/${id}/extrato`), { params: { ano } }).subscribe({
      next: (e) => this.ext.set(e),
      error: (e) => this.falhou(e),
    });
  }

  private recarregar() {
    this.carregar();
    if (this.sel()) this.carregarExtrato(this.sel()!, this.ano());
  }

  protected abrir(id: number) {
    this.sel.set(id);
    this.marcados.set(new Set());
    this.preencherForm();
  }

  private preencherForm() {
    const c = this.atual();
    if (!c) return this.form.set(null);
    const p = (x: number) => Math.round(Number(x) * 10000) / 100;
    this.form.set({
      nome: c.nome,
      apelidos: [...c.apelidos],
      pctTela: p(c.pct),
      encTela: p(c.encargos),
      repassa: c.repassa,
      regras: c.regras.map((r) => ({ apelido: r.apelido, pctTela: p(r.pct), encTela: p(r.encargos ?? 0), repassa: r.repassa })),
      pix: c.pix ?? '',
      observacao: c.observacao ?? '',
      ativo: c.ativo,
    });
  }

  protected irPara(ev: Event, mes: number) {
    ev.preventDefault();
    document.getElementById('m' + mes)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  protected buscar(t: string) {
    this.q.set(t);
    clearTimeout(this.tBusca);
    if (t.trim().length < 2) return this.achados.set([]);
    this.tBusca = setTimeout(
      () =>
        this.http.get<Achado[]>(this.url('/buscar'), { params: { q: t } }).subscribe({
          next: (r) => this.achados.set(r),
          error: (e) => this.falhou(e),
        }),
      300,
    );
  }

  protected limpar() {
    this.marcados.set(new Set());
  }

  protected alternar(id: number) {
    const s = new Set(this.marcados());
    if (s.has(id)) s.delete(id);
    else s.add(id);
    this.marcados.set(s);
  }

  protected marcarMes(m: MesExtrato, on: boolean) {
    const s = new Set(this.marcados());
    m.clientes
      .flatMap((g) => g.linhas)
      .filter((r) => r.situacao === 'pendente' || r.situacao === 'aguardando')
      .forEach((r) => (on ? s.add(r.id) : s.delete(r.id)));
    this.marcados.set(s);
  }

  protected pagar() {
    const ids = [...this.marcados()];
    this.http.post<{ pagos: number }>(this.url('/repasses/pagar'), { ids, pago_em: this.pagoEm }).subscribe({
      next: (r) => {
        this.feito(`${r.pagos} repasse(s) marcados como pagos em ${dataBr(this.pagoEm)}.`);
        this.marcados.set(new Set());
        this.recarregar();
      },
      error: (e) => this.falhou(e),
    });
  }

  protected reabrir(r: Repasse) {
    this.http.post(this.url('/repasses/reabrir'), { ids: [r.id] }).subscribe({
      next: () => this.recarregar(),
      error: (e) => this.falhou(e),
    });
  }

  protected ajustar(r: Repasse) {
    const v = prompt(
      `Valor do parceiro para ${r.cliente} (vazio = volta para a regra):`,
      String(r.valor).replace('.', ','),
    );
    if (v === null) return;
    const obs = prompt('Motivo / observação:', r.observacao ?? '') ?? r.observacao;
    const valor = v.trim() ? Number(v.replace(/\./g, '').replace(',', '.')) : null;
    if (valor !== null && Number.isNaN(valor)) return this.erro.set('Valor inválido');
    this.http.put(this.url(`/repasses/${r.id}`), { valor, observacao: obs }).subscribe({
      next: () => this.recarregar(),
      error: (e) => this.falhou(e),
    });
  }

  protected semRepasse(r: Repasse) {
    this.http
      .put(this.url(`/repasses/${r.id}`), { sem_repasse: r.situacao !== 'sem_repasse', observacao: r.observacao })
      .subscribe({ next: () => this.recarregar(), error: (e) => this.falhou(e) });
  }

  protected usarFormula(f: { pctTela: number; encTela: number }, v: Formula) {
    if (v === 'trust') {
      f.pctTela = 50;
      f.encTela = 15;
    } else if (v === 'pct') {
      f.encTela = 0;
    } else if (!f.encTela) {
      f.encTela = 10;
    }
  }

  protected textoCondicao(a: Acordo) {
    let t = CONDICAO[a.condicao] ?? a.condicao;
    if (a.condicao === 'apos_parcela') t = `após a ${a.parcela_n}ª parcela recebida`;
    if (a.tipo === 'mensal') t += a.meses ? ` · ${a.meses} meses` : ' · sem fim';
    return `${t} · desde ${dataBr(a.inicio)}`;
  }

  protected novoAcordo() {
    this.acForm.set({
      id: null, tipo: 'indicacao', grupo: '', cota: '', cliente: '', valor: 250, inicio: hojeIso(),
      meses: null, condicao: 'apos_parcela', parcela_n: 2, pagos: [], observacao: '', ativo: true,
    });
  }

  protected editarAcordo(a: Acordo) {
    this.acForm.set({
      id: a.id, tipo: a.tipo, grupo: a.grupo ?? '', cota: a.cota ?? '', cliente: a.cliente ?? '', valor: Number(a.valor),
      inicio: a.inicio, meses: a.meses, condicao: a.condicao, parcela_n: a.parcela_n, pagos: a.pagos ?? [],
      observacao: a.observacao ?? '', ativo: a.ativo,
    });
  }

  protected salvarAcordo(parceiroId: number) {
    const a = this.acForm()!;
    const { id, ...corpo } = a;
    const req = id
      ? this.http.put(this.url(`/acordos/${id}`), { ...corpo, meses: corpo.meses || null })
      : this.http.post(this.url(`/${parceiroId}/acordos`), { ...corpo, meses: corpo.meses || null });
    req.subscribe({
      next: () => {
        this.feito('Acordo salvo.');
        this.acForm.set(null);
        this.recarregar();
      },
      error: (e) => this.falhou(e),
    });
  }

  protected apagarAcordo(a: Acordo) {
    if (!confirm('Apagar o acordo? O que não foi pago sai; os pagos ficam no extrato.')) return;
    this.http.delete(this.url(`/acordos/${a.id}`)).subscribe({
      next: () => this.recarregar(),
      error: (e) => this.falhou(e),
    });
  }

  protected lancarAvulso(id: number) {
    if (!this.av.cliente || this.av.valor == null) return this.erro.set('Informe cliente e valor');
    this.http.post(this.url(`/${id}/repasses`), this.av).subscribe({
      next: () => {
        this.feito('Lançado.');
        this.av = { data: hojeIso(), cliente: '', valor: null, tipo: this.av.tipo, observacao: '' };
        this.recarregar();
      },
      error: (e) => this.falhou(e),
    });
  }

  private corpo() {
    const f = this.form()!;
    return {
      nome: f.nome,
      apelidos: f.apelidos,
      pct: (f.pctTela || 0) / 100,
      encargos: (f.encTela || 0) / 100,
      repassa: f.repassa,
      regras: f.regras
        .filter((r) => r.apelido.trim())
        .map((r) => ({ apelido: r.apelido, pct: (r.pctTela || 0) / 100, encargos: (r.encTela || 0) / 100, repassa: r.repassa })),
      pix: f.pix,
      observacao: f.observacao,
      ativo: f.ativo,
    };
  }

  protected salvar(id: number) {
    this.http.put<{ sem_cadastro: SemCadastro[] }>(this.url(`/${id}`), this.corpo()).subscribe({
      next: (r) => {
        this.semCadastro.set(r.sem_cadastro);
        this.feito('Parceiro salvo; pendentes recalculados.');
        this.recarregar();
      },
      error: (e) => this.falhou(e),
    });
  }

  protected apagar(id: number) {
    if (!confirm('Apagar o parceiro e os repasses pendentes dele?')) return;
    this.http.delete(this.url(`/${id}`)).subscribe({
      next: () => {
        this.sel.set(null);
        this.ext.set(null);
        this.carregar(true);
      },
      error: (e) => this.falhou(e),
    });
  }

  protected cadastrar(texto: string, repassa = true) {
    this.http.post<{ id: number }>(this.url(), { nome: texto, repassa }).subscribe({
      next: (r) => {
        this.feito(
          repassa
            ? `${texto} cadastrado com 70% da bruta. Confira a regra em Cadastro.`
            : `${texto} cadastrado como só registro (sem comissão a pagar).`,
        );
        this.sel.set(r.id);
        this.aba.set('Cadastro');
        this.carregar(true);
      },
      error: (e) => this.falhou(e),
    });
  }

  protected apelidoDe(texto: string, id: string) {
    const c = this.painel()?.parceiros.find((p) => p.id === Number(id));
    if (!c) return;
    const corpo = {
      nome: c.nome,
      apelidos: [...c.apelidos, texto],
      pct: c.pct,
      encargos: c.encargos,
      repassa: c.repassa,
      regras: c.regras,
      pix: c.pix,
      observacao: c.observacao,
      ativo: c.ativo,
    };
    this.http.put<{ sem_cadastro: SemCadastro[] }>(this.url(`/${c.id}`), corpo).subscribe({
      next: (r) => {
        this.semCadastro.set(r.sem_cadastro);
        this.feito(`${texto} agora conta como ${c.nome}.`);
        this.recarregar();
      },
      error: (e) => this.falhou(e),
    });
  }

  protected criarDaBase() {
    this.ocupado.set(true);
    this.http.post<{ criados: string[]; sem_cadastro: SemCadastro[] }>(this.url('/criar-da-base'), {}).subscribe({
      next: (r) => {
        this.ocupado.set(false);
        this.semCadastro.set(r.sem_cadastro);
        this.feito(r.criados.length ? `Criados: ${r.criados.join(', ')} (70% da bruta; ajuste em Cadastro).` : 'Nada novo na base.');
        this.carregar();
      },
      error: (e) => this.falhou(e),
    });
  }

  protected sincronizar() {
    this.ocupado.set(true);
    this.http
      .post<{
        novos: number;
        religados: number;
        removidos: number;
        sem_cadastro: SemCadastro[];
        pagamentos: { abatidos: number; desfeitos: number; sobras: Sobra[] };
      }>(this.url('/sincronizar'), {})
      .subscribe({
        next: (r) => {
          this.ocupado.set(false);
          this.semCadastro.set(r.sem_cadastro);
          this.sobras.set(r.pagamentos.sobras);
          this.feito(
            `Base conferida: ${r.novos} novo(s), ${r.religados} religado(s), ${r.removidos} removido(s); ` +
              `${r.pagamentos.abatidos} abatido(s) pelas contas a pagar.`,
          );
          this.recarregar();
        },
        error: (e) => this.falhou(e),
      });
  }

  protected importar(ev: Event) {
    const input = ev.target as HTMLInputElement;
    const arq = input.files?.[0];
    input.value = '';
    if (!arq) return;
    const fd = new FormData();
    fd.append('arquivo', arq);
    this.ocupado.set(true);
    this.http
      .post<{
        linhas: number;
        criados: number;
        atualizados: number;
        ligados_base: number;
        ja_importados: number;
        parceiros_novos: string[];
        regras: string[];
        acordos: number;
        sincronizacao: { sem_cadastro: SemCadastro[]; pagamentos: { sobras: Sobra[] } };
      }>(this.url('/importar-planilha'), fd)
      .subscribe({
        next: (r) => {
          this.ocupado.set(false);
          this.semCadastro.set(r.sincronizacao.sem_cadastro);
          this.sobras.set(r.sincronizacao.pagamentos.sobras);
          this.feito(
            `Planilha: ${r.linhas} linha(s), ${r.criados} nova(s), ${r.atualizados} atualizada(s), ` +
              (r.acordos ? `${r.acordos} consórcio(s) viraram acordo fixo, ` : '') +
              `${r.ligados_base} ligada(s) à base, ${r.ja_importados} já importada(s).` +
              (r.parceiros_novos.length ? ` Parceiros novos: ${r.parceiros_novos.join(', ')}.` : '') +
              (r.regras.length ? ` Regras: ${r.regras.join('; ')}.` : ''),
          );
          this.recarregar();
        },
        error: (e) => this.falhou(e),
      });
  }
}
