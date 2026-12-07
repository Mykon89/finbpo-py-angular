import { Component, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { DataBrPipe } from '../core/formato';
import { Categoria, OpcaoPendencia, Pendencia, ResumoPendencias } from '../core/models';
import { Perfil } from '../core/perfil';
import { SeletorCategoria } from '../core/seletor-categoria';

@Component({
  selector: 'app-decisoes',
  imports: [FormsModule, DataBrPipe, SeletorCategoria],
  template: `
    <header class="cabecalho">
      <h1>Central de decisões</h1>
      <div class="acoes">
        <select [ngModel]="status()" (ngModelChange)="status.set($event)" aria-label="Situação">
          <option value="aberta">Abertas</option>
          <option value="resolvida">Resolvidas</option>
          <option value="descartada">Descartadas</option>
        </select>
        <button
          type="button"
          class="primario verificar"
          [disabled]="verificando()"
          [attr.aria-busy]="verificando()"
          (click)="verificar()"
        >
          @if (verificando()) {
            <span class="giro" aria-hidden="true"></span> Verificando…
          } @else {
            Verificar agora
          }
        </button>
      </div>
    </header>
    @if (resultado(); as r) {
      <p class="resultado" [class.falha]="r.falha" role="status">
        {{ r.texto }}
        <button type="button" class="link" (click)="resultado.set(null)">fechar</button>
      </p>
    }
    <p class="sutil">
      O que o sistema não soube resolver sozinho. Responda e deixe
      <strong>"Sempre fazer assim"</strong>
      marcado: a próxima situação igual é resolvida sem perguntar.
    </p>
    @if (resumo(); as r) {
      <section class="grade-kpi">
        <div class="cartao kpi">
          <span>Perguntas abertas</span><strong>{{ r.abertas }}</strong>
        </div>
        <div class="cartao kpi">
          <span>Resolvido sozinho no mês</span><strong>{{ r.resolvidas_sozinho_no_mes }}</strong>
        </div>
        <div class="cartao kpi">
          <span>Automático no mês</span
          ><strong>{{ r.automatico_pct === null ? '—' : r.automatico_pct + '%' }}</strong>
        </div>
      </section>
    }
    @if (erro()) {
      <p class="erro">{{ erro() }}</p>
    }
    @for (p of lista(); track p.id) {
      <article class="cartao pergunta">
        <header>
          <span class="status" data-s="parcial">{{ p.tipo_rotulo }}</span>
          <span class="sutil pequeno"
            >{{ p.criada_em | dataBr }} · {{ p.ocorrencias }} caso(s)</span
          >
        </header>
        <h2>{{ p.titulo }}</h2>
        @if (p.descricao) {
          <p class="sutil">{{ p.descricao }}</p>
        }
        @if (p.lancamentos?.length) {
          <ul class="lancamentos">
            @for (l of p.lancamentos; track $index) {
              <li [class.entrada]="l.includes(' + R$')" [class.saida]="l.includes(' - R$')">
                {{ l }}
              </li>
            }
          </ul>
        }
        @if (p.extratos?.length) {
          <p class="pequeno origem">
            📄 {{ p.extratos!.length > 1 ? 'Extratos' : 'Extrato' }}: {{ p.extratos!.join(' · ') }}
          </p>
        }
        @if (p.status === 'aberta' && !perfil.leitor()) {
          <div class="opcoes">
            @for (o of p.opcoes; track o.id) {
              <label class="opcao">
                <input
                  type="radio"
                  [name]="'p' + p.id"
                  [value]="o.id"
                  [(ngModel)]="escolha[p.id]"
                />
                {{ o.rotulo }}
                @if (o.id === p.sugestao) {
                  <span class="sugerida">sugerida</span>
                }
              </label>
              @if (escolha[p.id] === o.id && o.campos?.length) {
                <div class="campos">
                  @for (c of o.campos; track c) {
                    @if (c === 'categoria_id') {
                      <app-categoria
                        [categorias]="categoriasPara(p)"
                        [sugeridas]="$any(p.contexto?.['categorias_sugeridas'])"
                        [(ngModel)]="valores[p.id][c]"
                      />
                    } @else {
                      <input
                        [placeholder]="rotuloCampo(c)"
                        [(ngModel)]="valores[p.id][c]"
                        [attr.aria-label]="rotuloCampo(c)"
                      />
                    }
                  }
                </div>
              }
            }
          </div>
          @if (p.tipo === 'ramo_detalhe' && p.contexto?.['ramo_codigo']) {
            <label class="sempre por-codigo"
              ><input type="checkbox" [(ngModel)]="valores[p.id]['por_codigo']" /> Usar este ramo
              para todo o código {{ p.contexto['ramo_codigo'] }} da
              {{ p.contexto['seguradora'] }}</label
            >
          }
          <footer>
            <label class="sempre"
              ><input type="checkbox" [(ngModel)]="sempre[p.id]" /> Sempre fazer assim</label
            >
            <button type="button" class="link perigo" (click)="descartar(p)">Descartar</button>
            <button
              type="button"
              class="primario"
              [disabled]="!escolha[p.id]"
              (click)="responder(p)"
            >
              Responder
            </button>
          </footer>
        } @else if (p.resposta) {
          <p class="pequeno">
            Resposta: <strong>{{ rotuloOpcao(p, p.resposta.opcao) }}</strong>
            {{ p.resposta.sempre ? '· virou regra' : '' }}
          </p>
        }
      </article>
    } @empty {
      <p class="cartao sutil">Nada por aqui. 🎉</p>
    }
  `,
  styles: `
    .verificar {
      display: inline-flex;
      align-items: center;
      gap: 8px;
    }
    .verificar[disabled] {
      opacity: 0.75;
      cursor: progress;
    }
    .giro {
      width: 14px;
      height: 14px;
      border: 2px solid currentColor;
      border-right-color: transparent;
      border-radius: 50%;
      animation: giro 0.8s linear infinite;
    }
    @keyframes giro {
      to {
        transform: rotate(360deg);
      }
    }
    .resultado {
      padding: 8px 12px;
      border-radius: 8px;
      background: rgba(22, 163, 74, 0.14);
      color: inherit;
    }
    .resultado.falha {
      background: rgba(239, 68, 68, 0.15);
    }
    .lancamentos {
      margin: 6px 0 10px;
      padding-left: 18px;
      font-size: 0.85rem;
    }
    .lancamentos .entrada {
      color: #15803d;
    }
    .lancamentos .saida {
      color: #b91c1c;
    }
    .acoes {
      display: flex;
      gap: 8px;
      align-items: center;
    }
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
      font-size: 1.3rem;
    }
    .pergunta {
      margin-bottom: 12px;
    }
    .pergunta header {
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    h2 {
      font-size: 1rem;
      margin: 8px 0 4px;
    }
    .opcoes {
      display: flex;
      flex-direction: column;
      gap: 6px;
      margin: 10px 0;
    }
    .opcao {
      flex-direction: row;
      align-items: center;
      gap: 8px;
      font-weight: normal;
    }
    .sugerida {
      font-size: 0.72rem;
      background: #dcfce7;
      color: #166534;
      border-radius: 8px;
      padding: 0 6px;
    }
    .campos {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-left: 26px;
    }
    footer {
      display: flex;
      gap: 12px;
      align-items: center;
      justify-content: flex-end;
    }
    .sempre {
      flex-direction: row;
      align-items: center;
      gap: 6px;
      margin-right: auto;
    }
    .pequeno {
      font-size: 0.8rem;
    }
    .perigo {
      color: var(--negativo);
    }
  `,
})
export class Decisoes {
  private api = inject(Api);
  private ent = inject(EntidadeAtual);
  protected perfil = inject(Perfil);
  status = signal('aberta');
  lista = signal<Pendencia[]>([]);
  resumo = signal<ResumoPendencias | null>(null);
  categorias = signal<Categoria[]>([]);
  erro = signal('');
  verificando = signal(false);
  resultado = signal<{ texto: string; falha: boolean } | null>(null);
  escolha: Record<number, string> = {};
  sempre: Record<number, boolean> = {};
  valores: Record<number, Record<string, unknown>> = {};

  constructor() {
    effect(() => this.carregar());
  }

  carregar() {
    const eid = this.ent.id();
    const st = this.status();
    if (!eid) return;
    this.api.pendencias(eid, st).subscribe((l) => {
      for (const p of l) {
        this.escolha[p.id] ??= p.sugestao ?? '';
        this.sempre[p.id] ??= true;
        this.valores[p.id] ??= {};
        const sug = p.contexto?.['categorias_sugeridas'] as number[] | undefined;
        if (sug?.length) this.valores[p.id]['categoria_id'] ??= sug[0]; // já vem com a mais provável
      }
      this.lista.set(l);
    });
    this.api.resumoPendencias(eid).subscribe((r) => this.resumo.set(r));
    if (!this.categorias().length)
      this.api.categorias(eid).subscribe((c) => this.categorias.set(c.filter((x) => x.ativo)));
  }

  /** Entrada: só categorias de receita (e não operacionais); saída: só de despesa. */
  categoriasPara(p: Pendencia) {
    const sinal = p.contexto?.['sinal'];
    const receita = ['receita_bruta', 'receitas_fin', 'nao_operacional'];
    const despesa = [
      'deducoes',
      'custos',
      'despesas_pessoal',
      'despesas_adm',
      'despesas_comerciais',
      'despesas_fin',
      'impostos_lucro',
      'nao_operacional',
    ];
    const ok = sinal === '+' ? receita : sinal === '-' ? despesa : null;
    return this.categorias().filter((c) => !ok || ok.includes(c.grupo_dre));
  }

  responder(p: Pendencia) {
    const eid = this.ent.id();
    if (!eid) return;
    this.erro.set('');
    this.api
      .responderPendencia(eid, p.id, this.escolha[p.id], this.valores[p.id], this.sempre[p.id])
      .subscribe({
        next: () => this.carregar(),
        error: (e) => this.erro.set(mensagemErro(e)),
      });
  }

  descartar(p: Pendencia) {
    const eid = this.ent.id();
    if (eid) this.api.descartarPendencia(eid, p.id).subscribe(() => this.carregar());
  }

  verificar() {
    const eid = this.ent.id();
    if (!eid || this.verificando()) return;
    this.verificando.set(true);
    this.resultado.set(null);
    this.api.verificarPendencias(eid).subscribe({
      next: (r) => {
        const x = r as Record<string, number>;
        const resolvidas = Math.max(0, (x['abertas_antes'] ?? 0) - (x['abertas_depois'] ?? 0));
        const hora = new Date().toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
        const partes = [
          resolvidas
            ? `${resolvidas} pergunta(s) resolvida(s) ou removida(s)`
            : 'nada novo para resolver',
          `${x['abertas_depois'] ?? 0} aberta(s)`,
        ];
        this.resultado.set({
          texto: `✓ Verificação concluída às ${hora}: ${partes.join(' · ')}.`,
          falha: false,
        });
        this.verificando.set(false);
        this.carregar();
      },
      error: (e) => {
        this.resultado.set({ texto: `✗ A verificação falhou: ${mensagemErro(e)}`, falha: true });
        this.verificando.set(false);
      },
    });
  }

  rotuloCampo(c: string) {
    return (
      {
        origem: 'Origem (KETTE, ISADORA ou ATUALPREV)',
        produtor: 'Produtora',
        parceiro: 'Parceiro',
        ramo: 'Ramo',
        iss: 'Valor do ISS (R$)',
        fornecedor: 'Nome do fornecedor ou sócio',
        descricao: 'Descrição da conta (opcional)',
      }[c] ?? c
    );
  }

  rotuloOpcao(p: Pendencia, id: string) {
    return p.opcoes.find((o: OpcaoPendencia) => o.id === id)?.rotulo ?? id;
  }
}
