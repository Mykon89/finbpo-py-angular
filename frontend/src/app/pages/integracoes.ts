import { Component, effect, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../core/api';
import { mensagemErro } from '../core/auth';
import { EntidadeAtual } from '../core/entidade-atual';
import { DataBrPipe } from '../core/formato';
import { FechamentoStatus, PastaStatus } from '../core/models';

@Component({
  selector: 'app-integracoes',
  imports: [FormsModule, DataBrPipe],
  template: `
    <header class="cabecalho"><h1>Integrações</h1></header>
    @if (erro()) {
      <p class="erro">{{ erro() }}</p>
    }
    <details class="cartao fech so-admin" [open]="!fech()?.propostas">
      <summary>
        <strong>FECHAMENTO DE PROPOSTAS</strong>
        @if (fech(); as f) {
          <span class="sutil">
            @if (f.propostas) {
              · {{ f.propostas }} propostas · atualizado {{ f.sincronizado_em | dataBr }}
              @if (f.resumo) {
                ({{ f.resumo }})
              }
            } @else {
              · não ligado: o vínculo e o "novo negócio" ficam só pela BASE
            }
          </span>
          @if (f.erro) {
            <span class="neg"> · não está atualizando</span>
          }
        }
      </summary>
      <div class="fech-form">
        <label class="largo"
          >Link da planilha no Google Sheets
          <input
            [(ngModel)]="linkFech"
            placeholder="https://docs.google.com/spreadsheets/d/.../edit"
            aria-label="Link da planilha FECHAMENTO"
        /></label>
        <button type="button" class="link" (click)="salvarFech()">Salvar link</button>
        <button
          type="button"
          class="primario"
          (click)="sincronizarFech()"
          [disabled]="sincronizando() || !fech()?.planilha_id"
        >
          {{ sincronizando() ? 'Sincronizando…' : 'Sincronizar agora' }}
        </button>
        <label class="link arquivo"
          >ou subir o .xlsx
          <input type="file" accept=".xlsx" hidden (change)="subirFech($event)" />
        </label>
      </div>
      @if (fech(); as f) {
        @if (f.erro) {
          <p class="neg">Última verificação falhou: {{ f.erro }}</p>
        }
        <p class="sutil pequeno">
          @if (f.planilha_id) {
            O sistema confere a planilha a cada {{ f.intervalo_minutos }} min e só baixa quando ela
            muda.
          }
          @if (f.conta_servico) {
            Acesso pela conta de serviço do Google (compartilhe a planilha com o e-mail dela, como
            leitor).
          } @else {
            Sem conta de serviço configurada: a planilha precisa estar com "qualquer pessoa com o
            link pode ver". Veja docs/FECHAMENTO.md para o acesso privado (recomendado).
          }
          @if (f.abas.length) {
            Abas lidas: {{ f.abas.join(', ') }}.
          }
          @if (f.novos_negocios !== null) {
            {{ f.novos_negocios }} comissões marcadas como novo negócio.
          }
        </p>
        @for (a of f.avisos; track a) {
          <p class="neg pequeno">{{ a }}</p>
        }
      }
    </details>

    @if (pasta(); as pst) {
      <details class="cartao fech so-admin">
        <summary>
          <strong>Pasta monitorada</strong>
          <span class="sutil">
            @if (pst.configurada) {
              · lida a cada {{ pst.intervalo_segundos }}s · {{ pst.arquivos.length }} arquivo(s)
              recentes
            } @else {
              · desligada (robôs e Claude in Chrome salvam nela; ver docs/ROBOS.md)
            }
          </span>
        </summary>
        @if (pst.configurada) {
          <div class="fech-form">
            <button type="button" class="primario" (click)="lerPasta()">Ler a pasta agora</button>
          </div>
          <table>
            <tbody>
              @for (a of pst.arquivos; track a.id) {
                <tr>
                  <td>{{ a.processado_em | dataBr }}</td>
                  <td>{{ a.nome }}</td>
                  <td>
                    <span class="status" [attr.data-s]="cssArquivo(a.situacao)">{{
                      a.situacao.replace('_', ' ')
                    }}</span>
                  </td>
                  <td class="sutil pequeno">{{ a.extratos }} {{ a.mensagem }}</td>
                </tr>
              } @empty {
                <tr>
                  <td class="sutil">Nenhum arquivo ainda.</td>
                </tr>
              }
            </tbody>
          </table>
        }
      </details>
    }

    <details class="cartao fech" open>
      <summary>
        <strong>Busca no e-mail das propostas</strong>
        @if (email(); as em) {
          <span class="sutil">
            ·
            {{
              em.configurado ? em.usuario + ' · últimos ' + em.meses + ' meses' : 'não configurada'
            }}
            @if (em.conexao) {
              · conexão {{ em.conexao }}
            }
          </span>
        }
      </summary>
      <p class="sutil pequeno">
        Usada para descobrir ramo e quem vendeu quando o cliente não está no FECHAMENTO.
        Configuração no .env (EMAIL_BUSCA_USUARIO, EMAIL_BUSCA_SENHA, EMAIL_PRODUTORES). Origem
        padrão quando o e-mail não cita parceiro: {{ email()?.origem_padrao }}.
      </p>
      <button type="button" class="botao" (click)="testarEmail()">Testar conexão</button>
    </details>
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
  `,
})
export class Integracoes {
  private api = inject(Api);
  private ent = inject(EntidadeAtual);
  fech = signal<FechamentoStatus | null>(null);
  pasta = signal<PastaStatus | null>(null);
  email = signal<{
    configurado: boolean;
    usuario: string | null;
    meses: number;
    origem_padrao: string;
    remetentes: number;
    conexao: string | null;
  } | null>(null);
  sincronizando = signal(false);
  erro = signal('');
  linkFech = '';

  constructor() {
    effect(() => {
      const eid = this.ent.id();
      if (!eid) return;
      this.api.pasta(eid).subscribe((p) => this.pasta.set(p));
      this.api.fechamento(eid).subscribe((f) => {
        this.fech.set(f);
        this.linkFech = f.planilha_id
          ? `https://docs.google.com/spreadsheets/d/${f.planilha_id}/edit`
          : '';
      });
    });
    this.api.emailBusca(false).subscribe((e) => this.email.set(e));
  }

  private aposFech = {
    next: (f: FechamentoStatus) => {
      this.fech.set(f);
      this.sincronizando.set(false);
    },
    error: (e: unknown) => {
      this.erro.set(mensagemErro(e));
      this.sincronizando.set(false);
    },
  };

  testarEmail() {
    this.api.emailBusca(true).subscribe((e) => this.email.set(e));
  }

  lerPasta() {
    const eid = this.ent.id();
    if (!eid) return;
    this.api
      .varrerPasta(eid)
      .subscribe({ next: (p) => this.pasta.set(p), error: (e) => this.erro.set(mensagemErro(e)) });
  }

  cssArquivo(s: string) {
    return s === 'importado' ? 'pago' : s === 'erro' ? 'cancelado' : 'aberto';
  }

  salvarFech() {
    const eid = this.ent.id();
    if (!eid) return;
    this.erro.set('');
    this.api.configurarFechamento(eid, this.linkFech.trim() || null).subscribe(this.aposFech);
  }

  sincronizarFech() {
    const eid = this.ent.id();
    if (!eid) return;
    this.erro.set('');
    this.sincronizando.set(true);
    this.api.sincronizarFechamento(eid).subscribe(this.aposFech);
  }

  subirFech(ev: Event) {
    const input = ev.target as HTMLInputElement;
    const arq = input.files?.[0];
    const eid = this.ent.id();
    input.value = '';
    if (!arq || !eid) return;
    this.sincronizando.set(true);
    this.api.importarFechamento(eid, arq).subscribe(this.aposFech);
  }
}
