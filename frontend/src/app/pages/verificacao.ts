import { Component, computed, effect, inject, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { brl, dataBr } from '../core/formato';
import { Integridade, VerificacaoDados } from '../core/models';

const ROTULOS: Record<string, string> = {
  data: 'Data',
  valor: 'Valor',
  descricao: 'Descrição',
  favorecido: 'Favorecido',
  possivel_conta: 'Possível conta',
  no_banco: 'No banco (mesmo valor)',
  recebido_em: 'Recebido em',
  esta: 'Esta',
  outra: 'A outra',
  ligado: 'Ligado',
  diferenca: 'Diferença',
  conta: 'Conta',
  igual_a: 'Igual ao nº',
  tipo: 'Tipo',
  vencimento: 'Vencimento',
  status: 'Situação',
  baixado: 'Baixado',
  saldo: 'Saldo',
  baixa_em: 'Baixa em',
  valor_baixa: 'Valor da baixa',
  pago_em: 'Pago em',
  dias: 'Dias',
  codigo: 'Extrato',
  seguradora: 'Seguradora',
  liquido: 'Líquido',
  recebido: 'Recebido',
  cliente: 'Cliente',
  bruta: 'Bruta',
  falta: 'Falta',
  parceiro: 'Parceiro',
  pago: 'Pago',
  sem_repasse: 'Sem repasse',
  titulo: 'Pergunta',
  falha: 'Falha',
  linhas: 'Linhas',
};
const DINHEIRO = new Set([
  'valor',
  'ligado',
  'diferenca',
  'baixado',
  'saldo',
  'valor_baixa',
  'liquido',
  'recebido',
  'bruta',
  'pago',
  'sem_repasse',
]);
const DATAS = new Set(['data', 'vencimento', 'baixa_em', 'pago_em', 'recebido_em']);
const OCULTOS = new Set([
  'chave',
  'igual_a',
  'transacao_id',
  'titulo_id',
  'extrato_id',
  'comissao_id',
  'pendencia_id',
  'repasse_id',
]);

@Component({
  selector: 'app-verificacao',
  imports: [FormsModule],
  template: `
    <header class="cabecalho">
      <h1>Verificação dos dados</h1>
      <div class="filtros">
        <label>
          Desde
          <input type="date" [ngModel]="desde()" (ngModelChange)="desde.set($event)" />
        </label>
        <button type="button" (click)="rodar()" [disabled]="carregando()">
          {{ carregando() ? 'Verificando…' : 'Verificar de novo' }}
        </button>
        <button type="button" class="secundario" (click)="copiarResumo()" [disabled]="!dados()">
          Copiar resumo (sem nomes)
        </button>
      </div>
    </header>
    <p class="sutil">
      Confere banco × contas × extratos × parceiros desde a data escolhida. Só lê: não muda nada. O
      resumo copiado tem só contagens e totais, sem nomes ou descrições.
    </p>
    @if (erro()) {
      <p class="erro">{{ erro() }}</p>
    }
    @if (copiado()) {
      <p class="ok">Resumo copiado.</p>
    }
    @if (dados(); as d) {
      <p>
        <strong>{{ problemas() }}</strong> verificações com algo a ver ·
        <strong>{{ okCount() }}</strong> sem nada.
      </p>
      @for (v of ordenadas(); track v.codigo) {
        <section class="cartao" [class.erro-borda]="v.total && v.gravidade === 'erro'">
          <button type="button" class="linha" (click)="alternar(v.codigo)" [disabled]="!v.total && !v.conferidos?.length">
            <span class="marca" [class]="v.total ? v.gravidade : 'ok'">
              {{ v.total ? (v.gravidade === 'erro' ? 'Erro' : 'Conferir') : 'OK' }}
            </span>
            <span class="nome">{{ v.titulo }}</span>
            <span class="num">{{ v.total }}</span>
            <span class="num sutil">{{ v.valor !== '0' ? brl(v.valor) : '' }}</span>
          </button>
          @if (aberto() === v.codigo && v.total) {
            <p class="sutil">Como corrigir: {{ v.como_corrigir }}</p>
            <div class="rolar">
              <table>
                <thead>
                  <tr>
                    @for (c of colunas(v); track c) {
                      <th>{{ rotulo(c) }}</th>
                    }
                    @if (conferivel(v)) {
                      <th></th>
                    }
                  </tr>
                </thead>
                <tbody>
                  @for (i of v.itens; track $index) {
                    <tr>
                      @for (c of colunas(v); track c) {
                        <td [class.num]="dinheiro(c)">{{ fmt(c, i[c]) }}</td>
                      }
                      @if (conferivel(v)) {
                        <td>
                          @if (i['chave']) {
                            <button
                              type="button"
                              class="secundario pequeno"
                              title="Está certo: não mostrar mais este item"
                              (click)="conferir(i, true)"
                              [disabled]="salvando()"
                            >
                              Conferido
                            </button>
                          }
                        </td>
                      }
                    </tr>
                  }
                </tbody>
              </table>
            </div>
            @if (v.total > v.itens.length) {
              <p class="sutil">Mostrando {{ v.itens.length }} de {{ v.total }}.</p>
            }
          }
          @if (v.conferidos?.length) {
            <details class="conferidos">
              <summary class="sutil">
                {{ v.conferidos.length }} marcado(s) como conferido(s), fora da contagem
              </summary>
              <ul>
                @for (i of v.conferidos; track i['chave']) {
                  <li>
                    {{ resumoItem(i) }}
                    <button
                      type="button"
                      class="secundario pequeno"
                      (click)="conferir(i, false)"
                      [disabled]="salvando()"
                    >
                      Desmarcar
                    </button>
                  </li>
                }
              </ul>
            </details>
          }
        </section>
      }
    }
  `,
  styles: `
    .filtros {
      display: flex;
      gap: 8px;
      align-items: end;
      flex-wrap: wrap;
    }
    .linha {
      all: unset;
      cursor: pointer;
      display: grid;
      grid-template-columns: 80px 1fr 60px 120px;
      gap: 8px;
      width: 100%;
      align-items: center;
    }
    .linha:disabled {
      cursor: default;
    }
    .marca {
      font-size: 0.75rem;
      font-weight: 600;
      padding: 2px 6px;
      border-radius: 4px;
      text-align: center;
    }
    .marca.erro {
      background: var(--negativo);
      color: #fff;
    }
    .marca.conferir {
      background: #f5c542;
      color: #222;
    }
    .marca.ok {
      background: var(--positivo, #2e7d32);
      color: #fff;
    }
    .erro-borda {
      border-left: 4px solid var(--negativo);
    }
    .rolar {
      overflow-x: auto;
    }
    .pequeno {
      padding: 2px 8px;
      font-size: 0.78rem;
    }
    .conferidos {
      margin-top: 6px;
    }
    .conferidos li {
      font-size: 0.82rem;
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
    }
    td {
      font-size: 0.82rem;
    }
    .erro {
      color: var(--negativo);
    }
    @media (max-width: 600px) {
      .linha {
        grid-template-columns: 70px 1fr 40px;
      }
      .linha .sutil {
        display: none;
      }
    }
  `,
})
export class Verificacao {
  private api = inject(Api);
  private ent = inject(EntidadeAtual);
  protected brl = brl;
  desde = signal(this.padrao());
  dados = signal<Integridade | null>(null);
  carregando = signal(false);
  salvando = signal(false);
  erro = signal('');
  copiado = signal(false);
  aberto = signal<string | null>(null);
  private pedido = 0;
  ordenadas = computed(() => {
    const peso = (v: VerificacaoDados) => (!v.total ? 2 : v.gravidade === 'erro' ? 0 : 1);
    return [...(this.dados()?.verificacoes ?? [])].sort((a, b) => peso(a) - peso(b));
  });
  problemas = computed(() => this.ordenadas().filter((v) => v.total).length);
  okCount = computed(() => this.ordenadas().filter((v) => !v.total).length);

  constructor() {
    effect(() => {
      if (this.ent.id()) untracked(() => this.rodar()); // só ao trocar de empresa; a data usa o botão
    });
  }

  private padrao() {
    const d = new Date();
    const m = new Date(d.getFullYear(), d.getMonth() - 2, 1); // data local (toISOString seria UTC)
    return `${m.getFullYear()}-${String(m.getMonth() + 1).padStart(2, '0')}-01`;
  }

  rodar() {
    const eid = this.ent.id();
    if (!eid) return;
    this.carregando.set(true);
    this.erro.set('');
    const pedido = ++this.pedido;
    this.api.integridade(eid, this.desde()).subscribe({
      next: (d) => {
        if (pedido !== this.pedido) return; // chegou depois de um pedido mais novo
        this.dados.set(d);
        this.carregando.set(false);
      },
      error: (e) => {
        this.erro.set(mensagemErro(e));
        this.carregando.set(false);
      },
    });
  }

  conferivel(v: VerificacaoDados) {
    return v.itens.some((i) => !!i['chave']);
  }

  resumoItem(i: Record<string, string | number | null>) {
    const partes = [i['descricao'] ?? i['codigo'] ?? i['cliente'] ?? i['parceiro'] ?? ''];
    for (const c of ['vencimento', 'data', 'pago_em', 'valor', 'liquido']) {
      if (i[c] !== undefined && i[c] !== null) partes.push(this.fmt(c, i[c]));
    }
    return partes.filter((x) => x !== '').join(' · ');
  }

  conferir(i: Record<string, string | number | null>, sim: boolean) {
    const eid = this.ent.id();
    const chave = i['chave'];
    if (!eid || !chave) return;
    this.salvando.set(true);
    this.api.marcarConferido(eid, String(chave), sim, this.resumoItem(i)).subscribe({
      next: () => {
        this.salvando.set(false);
        this.rodar();
      },
      error: (e) => {
        this.erro.set(mensagemErro(e));
        this.salvando.set(false);
      },
    });
  }

  alternar(c: string) {
    this.aberto.set(this.aberto() === c ? null : c);
  }

  colunas(v: VerificacaoDados) {
    const cs = new Set<string>();
    for (const i of v.itens) for (const k of Object.keys(i)) if (!OCULTOS.has(k)) cs.add(k);
    return [...cs].filter((k) => v.itens.some((i) => i[k] !== null && i[k] !== ''));
  }

  rotulo(c: string) {
    return ROTULOS[c] ?? c;
  }

  dinheiro(c: string) {
    return DINHEIRO.has(c);
  }

  fmt(c: string, x: string | number | null | undefined) {
    if (x === null || x === undefined) return '—';
    if (DINHEIRO.has(c)) return brl(x);
    if (DATAS.has(c)) return dataBr(String(x));
    return String(x);
  }

  copiarResumo() {
    const d = this.dados();
    if (!d) return;
    const txt = [`Verificação desde ${this.desde()}`]
      .concat(d.resumo.map((r) => `${r.codigo}: ${r.total} (${r.gravidade}) R$ ${r.valor}`))
      .join('\n');
    navigator.clipboard?.writeText(txt).then(() => this.copiado.set(true));
  }
}
