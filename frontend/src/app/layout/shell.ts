import { Component, OnInit, computed, effect, inject, signal, untracked } from '@angular/core';
import { NavigationEnd, Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { filter } from 'rxjs';
import { Api } from '../core/api';
import { Auth } from '../core/auth';
import { Perfil } from '../core/perfil';
import { EntidadeAtual } from '../core/entidade-atual';
import { SEGMENTOS, Segmento } from '../core/models';

interface ItemMenu {
  link: string;
  rotulo: string;
  area: string;
}
interface Grupo {
  nome: string;
  itens: ItemMenu[];
  segmentos?: Segmento[];
  admin?: boolean;
}

function lerAbertos(): string[] {
  try {
    return JSON.parse(localStorage.getItem('menu-abertos') ?? '[]');
  } catch {
    return [];
  }
}

@Component({
  selector: 'app-shell',
  imports: [RouterOutlet, RouterLink, RouterLinkActive],
  template: `
    <aside class="lateral">
      <div class="marca">FinBPO</div>
      <label class="rotulo" for="sel-entidade">Entidade</label>
      <select id="sel-entidade" [value]="ent.id() ?? ''" (change)="trocar($event)">
        @for (e of ent.lista(); track e.id) {
          <option [value]="e.id" [selected]="e.id === ent.id()">{{ e.nome }}</option>
        } @empty {
          <option value="">Nenhuma cadastrada</option>
        }
      </select>
      @if (ent.atual(); as a) {
        <span class="selo">{{ segmentos[a.segmento] }}</span>
      }
      @if (perfil.leitor()) {
        <span class="consulta">Modo consulta · {{ perfil.eu()?.grupo }}</span>
      }
      <button type="button" class="hamburguer" (click)="aberto.set(!aberto())" aria-label="Menu">
        ☰ Menu
      </button>
      <nav [class.fechado]="!aberto()">
        @for (g of grupos(); track g.nome) {
          <button
            type="button"
            class="grupo"
            (click)="alternar(g.nome)"
            [attr.aria-expanded]="expandido(g)"
          >
            <span>{{ g.nome }}</span>
            @if (!expandido(g) && g.temDecisoes && abertas()) {
              <span class="contador">{{ abertas() }}</span>
            }
            <span class="seta" [class.girada]="expandido(g)">›</span>
          </button>
          @if (expandido(g)) {
            @for (m of g.itens; track m.link) {
              <a
                [routerLink]="m.link"
                routerLinkActive="ativo"
                class="sub"
                (click)="aberto.set(false)"
                >{{ m.rotulo }}
                @if (m.area === 'decisoes' && abertas()) {
                  <span class="contador">{{ abertas() }}</span>
                }
              </a>
            }
          }
        }
      </nav>
      <button class="sair" type="button" (click)="auth.sair()">Sair</button>
    </aside>
    <main class="conteudo" [class.somente-leitura]="perfil.leitor()">
      <router-outlet />
    </main>
  `,
  styles: `
    :host {
      display: grid;
      grid-template-columns: 240px 1fr;
      min-height: 100vh;
    }
    .lateral {
      background: var(--lateral);
      color: var(--lateral-texto);
      padding: 20px 16px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .marca {
      font-size: 1.4rem;
      font-weight: 700;
      margin-bottom: 16px;
    }
    .rotulo {
      font-size: 0.75rem;
      text-transform: uppercase;
      opacity: 0.7;
    }
    .selo {
      font-size: 0.75rem;
      opacity: 0.8;
    }
    nav {
      display: flex;
      flex-direction: column;
      margin-top: 16px;
      gap: 2px;
    }
    .consulta {
      font-size: 0.75rem;
      background: rgba(255, 255, 255, 0.12);
      border-radius: 6px;
      padding: 4px 8px;
    }
    .secao {
      margin-top: 14px;
      font-size: 0.7rem;
      text-transform: uppercase;
      opacity: 0.6;
      padding: 0 10px;
    }
    .contador {
      background: #ef4444;
      color: #fff;
      border-radius: 10px;
      padding: 0 7px;
      font-size: 0.72rem;
      margin-left: 6px;
    }
    .grupo {
      display: flex;
      align-items: center;
      gap: 6px;
      background: none;
      border: 0;
      color: inherit;
      font: inherit;
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      opacity: 0.75;
      padding: 10px 10px 4px;
      cursor: pointer;
      text-align: left;
    }
    .grupo:hover {
      opacity: 1;
    }
    .grupo span:first-child {
      flex: 1;
    }
    .seta {
      transition: transform 0.15s;
      font-size: 1rem;
    }
    .seta.girada {
      transform: rotate(90deg);
    }
    .sub {
      padding-left: 18px !important;
    }
    .hamburguer {
      display: none;
    }
    nav a {
      color: inherit;
      text-decoration: none;
      padding: 8px 10px;
      border-radius: 6px;
    }
    nav a:hover,
    nav a.ativo {
      background: rgba(255, 255, 255, 0.12);
    }
    .sair {
      margin-top: auto;
    }
    .conteudo {
      padding: 24px;
      overflow-x: auto;
    }
    @media (max-width: 760px) {
      :host {
        grid-template-columns: 1fr;
      }
      .lateral {
        padding: 12px 16px;
      }
      .hamburguer {
        display: block;
        margin-top: 8px;
      }
      nav {
        margin-top: 8px;
      }
      nav.fechado {
        display: none;
      }
      .sair {
        margin-top: 8px;
      }
      .conteudo {
        padding: 16px;
      }
    }
  `,
})
export class Shell implements OnInit {
  protected ent = inject(EntidadeAtual);
  protected auth = inject(Auth);
  protected perfil = inject(Perfil);
  private api = inject(Api);
  private router = inject(Router);
  protected segmentos = SEGMENTOS;
  protected abertas = signal(0);
  protected aberto = signal(false);
  private readonly menu: Grupo[] = [
    {
      nome: 'Visão geral',
      itens: [
        { link: '/painel', rotulo: 'Painel', area: 'painel' },
        { link: '/fechamento-mes', rotulo: 'Fechamento do mês', area: 'painel' },
        { link: '/decisoes', rotulo: 'Central de decisões', area: 'decisoes' },
      ],
    },
    {
      nome: 'Financeiro',
      itens: [
        { link: '/titulos/pagar', rotulo: 'Contas a pagar', area: 'pagar' },
        { link: '/titulos/receber', rotulo: 'Contas a receber', area: 'receber' },
        { link: '/recorrencias', rotulo: 'Recorrências', area: 'recorrencias' },
      ],
    },
    {
      nome: 'Comissões',
      segmentos: ['corretora'],
      itens: [
        { link: '/extratos', rotulo: 'Extratos das seguradoras', area: 'comissoes' },
        { link: '/comissoes', rotulo: 'Base de comissões', area: 'comissoes' },
        { link: '/previsao', rotulo: 'Previsão de recebimentos', area: 'previsao' },
        {
          link: '/comissao-produtoras',
          rotulo: 'Comissões das produtoras',
          area: 'comissao_produtoras',
        },
        { link: '/parceiros', rotulo: 'Comissões dos parceiros', area: 'parceiros' },
        { link: '/minha-comissao', rotulo: 'Minha comissão', area: 'minha_comissao' },
      ],
    },
    {
      nome: 'Banco',
      itens: [
        { link: '/importar', rotulo: 'Contas e extratos', area: 'lancamentos' },
        { link: '/lancamentos', rotulo: 'Lançamentos', area: 'lancamentos' },
        { link: '/conciliacao', rotulo: 'Conciliação', area: 'conciliacao' },
      ],
    },
    {
      nome: 'Configurações',
      itens: [
        { link: '/plano-contas', rotulo: 'Plano de contas', area: 'plano_contas' },
        { link: '/aprendizado', rotulo: 'O que o sistema aprendeu', area: 'aprendizado' },
        { link: '/entidades', rotulo: 'Entidades', area: 'entidades' },
      ],
    },
    {
      nome: 'Administração',
      admin: true,
      itens: [
        { link: '/verificacao', rotulo: 'Verificação dos dados', area: '' },
        { link: '/integracoes', rotulo: 'Integrações', area: '' },
        { link: '/acessos', rotulo: 'Usuários e acessos', area: '' },
        { link: '/auditoria', rotulo: 'Auditoria', area: '' },
        { link: '/privacidade', rotulo: 'Privacidade (LGPD)', area: '' },
      ],
    },
  ];
  private url = signal('');
  private abertosSalvos = signal<string[]>(lerAbertos());
  /** Grupos da empresa selecionada, só com as telas liberadas para o usuário. */
  protected grupos = computed(() => {
    const seg = this.ent.atual()?.segmento;
    this.perfil.eu();
    return this.menu
      .filter((g) => (g.admin ? this.perfil.admin() : true))
      .filter((g) => !g.segmentos || (seg && g.segmentos.includes(seg)))
      .map((g) => ({
        ...g,
        itens: g.itens.filter((m) => g.admin || this.perfil.pode(m.area)),
        temDecisoes: g.itens.some((m) => m.area === 'decisoes'),
      }))
      .filter((g) => g.itens.length);
  });

  protected expandido(g: Grupo) {
    return (
      this.abertosSalvos().includes(g.nome) || g.itens.some((m) => this.url().startsWith(m.link))
    );
  }

  protected alternar(nome: string) {
    const atual = this.abertosSalvos();
    const g = this.grupos().find((x) => x.nome === nome);
    const aberto = g ? this.expandido(g) : false;
    const novo = aberto ? atual.filter((n) => n !== nome) : [...atual, nome];
    if (aberto && g?.itens.some((m) => this.url().startsWith(m.link))) return; // grupo da tela atual fica aberto
    this.abertosSalvos.set(novo);
    try {
      localStorage.setItem('menu-abertos', JSON.stringify(novo));
    } catch {
      /* navegador sem armazenamento: só não lembra */
    }
  }

  constructor() {
    this.auth.aoSair.push(() => this.perfil.limpar());
    this.url.set(this.router.url);
    this.router.events
      .pipe(filter((e) => e instanceof NavigationEnd))
      .subscribe((e) => this.url.set((e as NavigationEnd).urlAfterRedirects));
    // trocou de empresa e a tela aberta não existe para ela: volta ao painel
    effect(() => {
      const grupos = this.grupos();
      const url = this.url();
      if (!this.ent.atual() || !url || url === '/' || url.startsWith('/sem-acesso')) return;
      const existe = grupos.some((g) => g.itens.some((m) => url.startsWith(m.link)));
      if (!existe && this.menu.some((g) => g.itens.some((m) => url.startsWith(m.link)))) {
        untracked(() => this.router.navigateByUrl('/painel'));
      }
    });
    effect(() => {
      const eid = this.ent.id();
      if (!eid || !this.perfil.pode('decisoes')) return;
      this.api.resumoPendencias(eid).subscribe((r) => this.abertas.set(r.abertas));
    });
  }

  ngOnInit() {
    this.ent.carregar();
    if (!this.perfil.eu()) this.perfil.carregar().subscribe();
  }

  trocar(ev: Event) {
    this.ent.selecionar(Number((ev.target as HTMLSelectElement).value) || null);
  }
}
