import {useEffect, useMemo, useRef, useState} from 'react';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import {
  ArrowLeft, Bot, Check, CheckCheck, CircleAlert, Facebook, Languages, LoaderCircle,
  MessageCircle, RefreshCw, Search, Send, Settings2, ShoppingCart, Sparkles, UserRound,
  Wifi, WifiOff,
} from 'lucide-react';
import {Link, useSearchParams} from 'react-router-dom';
import api, {apiError} from '../api';
import type {
  Conversation, ConversationSummary, IntegrationSummary, Message, Paginated,
} from '../types';
import {Loading, PageHeader} from '../components/UI';

function timeLabel(value: string | null | undefined) {
  if (!value) return '';
  return new Intl.DateTimeFormat('fr-FR', {hour: '2-digit', minute: '2-digit'}).format(new Date(value));
}

function dateLabel(value: string | null | undefined) {
  if (!value) return '';
  const date = new Date(value);
  const today = new Date();
  if (date.toDateString() === today.toDateString()) return 'Aujourd’hui';
  return new Intl.DateTimeFormat('fr-FR', {day: '2-digit', month: 'short'}).format(date);
}

function MessageState({message}: {message: Message}) {
  if (message.direction !== 'OUT') return null;
  if (message.status === 'FAILED') return <CircleAlert className="msg-state failed" aria-label="Échec"/>;
  if (message.status === 'READ') return <CheckCheck className="msg-state read" aria-label="Lu"/>;
  if (message.status === 'DELIVERED') return <CheckCheck className="msg-state" aria-label="Livré"/>;
  if (message.status === 'QUEUED' || message.status === 'SENDING') return <LoaderCircle className="msg-state spin" aria-label="Envoi en cours"/>;
  return <Check className="msg-state" aria-label={message.status || 'Envoyé'}/>;
}

function channelName(channel: ConversationSummary['channel']) {
  return channel === 'WHATSAPP' ? 'WhatsApp' : 'Messenger';
}

export default function Inbox() {
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const initialId = Number(params.get('conversation')) || null;
  const [selectedId, setSelectedId] = useState<number | null>(initialId);
  const [channel, setChannel] = useState<'ALL'|'WHATSAPP'|'MESSENGER'>('ALL');
  const [search, setSearch] = useState('');
  const [text, setText] = useState('');
  const [composerError, setComposerError] = useState('');
  const [mobileChatOpen, setMobileChatOpen] = useState(Boolean(initialId));
  const bottomRef = useRef<HTMLDivElement>(null);
  const textRef = useRef<HTMLTextAreaElement>(null);

  const conversations = useQuery({
    queryKey: ['conversations'],
    queryFn: () => api.get<Paginated<ConversationSummary>>('/communications/conversations/?page_size=100&ordering=-last_message_at').then(r => r.data.results),
    refetchInterval: 3000,
  });

  const detail = useQuery({
    queryKey: ['conversation', selectedId],
    enabled: Boolean(selectedId),
    queryFn: () => api.get<Conversation>(`/communications/conversations/${selectedId}/`).then(r => r.data),
    refetchInterval: 2500,
  });

  const integrations = useQuery({
    queryKey: ['integration-status'],
    queryFn: () => api.get<IntegrationSummary>('/communications/integrations/status/').then(r => r.data),
    staleTime: 15000,
    refetchInterval: 30000,
  });

  const rows = useMemo(() => (conversations.data || []).filter(item => {
    const matchesChannel = channel === 'ALL' || item.channel === channel;
    const term = search.trim().toLowerCase();
    const matchesSearch = !term || `${item.customer_name} ${item.title} ${item.last_message_preview}`.toLowerCase().includes(term);
    return matchesChannel && matchesSearch;
  }), [conversations.data, channel, search]);

  useEffect(() => {
    if (!selectedId && rows[0]) setSelectedId(rows[0].id);
    if (selectedId && !rows.some(row => row.id === selectedId) && rows[0]) setSelectedId(rows[0].id);
  }, [rows, selectedId]);

  const currentSummary = (conversations.data || []).find(item => item.id === selectedId) || null;
  const current = detail.data || null;
  const channelState = current
    ? integrations.data?.channels.find(item => item.channel === current.channel)
    : undefined;
  const configured = channelState?.configured ?? true;
  const canSend = channelState?.can_send ?? configured;

  const markRead = useMutation({
    mutationFn: (id: number) => api.post(`/communications/conversations/${id}/mark-read/`),
    onMutate: async (id) => {
      await qc.cancelQueries({queryKey: ['conversations']});
      qc.setQueryData<ConversationSummary[]>(['conversations'], old => old?.map(c => c.id === id ? {...c, unread_count: 0} : c));
      qc.setQueryData<Conversation>(['conversation', id], old => old ? {
        ...old,
        unread_count: 0,
        messages: old.messages.map(m => m.direction === 'IN' ? {...m, is_read: true} : m),
      } : old);
    },
    onSettled: (_data, _error, id) => {
      qc.invalidateQueries({queryKey: ['conversations']});
      qc.invalidateQueries({queryKey: ['conversation', id]});
    },
  });

  useEffect(() => {
    if (currentSummary?.unread_count && currentSummary.id === selectedId) markRead.mutate(currentSummary.id);
    if (selectedId) {
      setParams(previous => {
        const next = new URLSearchParams(previous);
        next.set('conversation', String(selectedId));
        return next;
      }, {replace: true});
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, currentSummary?.unread_count]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({block: 'end'});
  }, [selectedId, current?.messages.length]);

  useEffect(() => {
    const area = textRef.current;
    if (!area) return;
    area.style.height = 'auto';
    area.style.height = `${Math.min(140, Math.max(44, area.scrollHeight))}px`;
  }, [text]);

  const send = useMutation({
    mutationFn: (body: string) => api.post<Message>(`/communications/conversations/${selectedId}/send-message/`, {body}).then(r => r.data),
    onMutate: async (body) => {
      setComposerError('');
      await qc.cancelQueries({queryKey: ['conversation', selectedId]});
      const previous = qc.getQueryData<Conversation>(['conversation', selectedId]);
      const optimisticId = -Date.now();
      const optimistic: Message = {
        id: optimisticId,
        direction: 'OUT',
        body,
        sender_name: 'Vous',
        language: current?.language || 'fr',
        intent: '',
        content_type: 'TEXT',
        is_ai_generated: false,
        is_read: true,
        status: 'QUEUED',
        sent_at: null,
        delivered_at: null,
        read_at: null,
        failed_at: null,
        error_message: '',
        created_at: new Date().toISOString(),
      };
      qc.setQueryData<Conversation>(['conversation', selectedId], old => old ? {...old, messages: [...old.messages, optimistic]} : old);
      setText('');
      return {previous, optimisticId, body};
    },
    onSuccess: (message, _body, context) => {
      qc.setQueryData<Conversation>(['conversation', selectedId], old => old ? {
        ...old,
        messages: old.messages.map(item => item.id === context?.optimisticId ? message : item),
      } : old);
    },
    onError: (error, _body, context) => {
      if (context?.previous) qc.setQueryData(['conversation', selectedId], context.previous);
      if (context?.body) setText(context.body);
      setComposerError(apiError(error, 'Le message n’a pas pu être envoyé.'));
    },
    onSettled: () => {
      qc.invalidateQueries({queryKey: ['conversations']});
      qc.invalidateQueries({queryKey: ['conversation', selectedId]});
    },
  });

  const retry = useMutation({
    mutationFn: (messageId: number) => api.post<Message>(`/communications/messages/${messageId}/retry/`).then(r => r.data),
    onMutate: (messageId) => {
      setComposerError('');
      qc.setQueryData<Conversation>(['conversation', selectedId], old => old ? {
        ...old,
        messages: old.messages.map(item => item.id === messageId ? {...item, status: 'QUEUED', error_message: ''} : item),
      } : old);
    },
    onError: (error) => setComposerError(apiError(error, 'Le renvoi a échoué.')),
    onSettled: () => qc.invalidateQueries({queryKey: ['conversation', selectedId]}),
  });

  const toggle = useMutation({
    mutationFn: (enabled: boolean) => api.post<Conversation>(`/communications/conversations/${selectedId}/toggle-ai/`, {enabled}).then(r => r.data),
    onSuccess: updated => {
      qc.setQueryData(['conversation', selectedId], updated);
      qc.invalidateQueries({queryKey: ['conversations']});
    },
    onError: error => setComposerError(apiError(error, 'Impossible de modifier le mode IA.')),
  });

  const submit = () => {
    const body = text.trim();
    if (!body || send.isPending || !current) return;
    if (!configured || !canSend) {
      setComposerError(`${channelName(current.channel)} n’est pas encore prêt pour l’envoi réel. Ouvrez “API & automatisations” pour terminer la connexion.`);
      return;
    }
    send.mutate(body);
  };

  const chooseConversation = (id: number) => {
    setSelectedId(id);
    setMobileChatOpen(true);
    setComposerError('');
  };

  return <div className="inbox-page">
    <PageHeader
      eyebrow="MESSAGERIE OMNICANALE"
      title="Conversations clients"
      subtitle="WhatsApp et Messenger dans une seule boîte de réception, avec un vendeur IA en malagasy ou en français."
      action={<Link className="btn btn-secondary" to="/integrations"><Settings2/>Configurer les canaux</Link>}
    />

    <div className={`wa-shell ${mobileChatOpen ? 'mobile-chat-open' : ''}`}>
      <aside className="wa-list" aria-label="Liste des conversations">
        <div className="wa-list-head">
          <div><span>BOÎTE DE RÉCEPTION</span><h2>Messages</h2></div>
          <div className="wa-total">{rows.length}</div>
        </div>
        <div className="wa-search"><Search/><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Rechercher un client ou un message"/></div>
        <div className="wa-tabs">
          {(['ALL','WHATSAPP','MESSENGER'] as const).map(value => <button type="button" key={value} className={channel === value ? 'active' : ''} onClick={() => setChannel(value)}>
            {value === 'ALL' ? 'Toutes' : value === 'WHATSAPP' ? 'WhatsApp' : 'Messenger'}
          </button>)}
        </div>
        <div className="wa-threads">
          {conversations.isLoading ? <Loading/> : conversations.isError ? <div className="wa-load-error"><CircleAlert/><b>Chargement impossible</b><button onClick={() => conversations.refetch()}>Réessayer</button></div> : rows.length ? rows.map(item => <button type="button" key={item.id} className={`wa-thread ${item.id === selectedId ? 'active' : ''}`} onClick={() => chooseConversation(item.id)}>
            <div className={`wa-avatar ${item.channel.toLowerCase()}`}>{item.channel === 'WHATSAPP' ? <MessageCircle/> : <Facebook/>}</div>
            <div className="wa-thread-copy">
              <div><b>{item.customer_name || item.title || 'Client'}</b><time>{dateLabel(item.last_message_at)}</time></div>
              <p>{item.last_message_preview || 'Nouvelle conversation'}</p>
            </div>
            {item.unread_count > 0 && <span className="wa-unread">{item.unread_count}</span>}
          </button>) : <div className="wa-empty-list"><MessageCircle/><b>Aucune conversation</b><span>Les nouveaux messages Meta apparaîtront automatiquement ici.</span></div>}
        </div>
      </aside>

      <section className="wa-chat" aria-label="Conversation ouverte">
        {selectedId && detail.isLoading ? <Loading/> : current ? <>
          <header className="wa-chat-head">
            <button className="wa-back" type="button" onClick={() => setMobileChatOpen(false)} aria-label="Retour aux conversations"><ArrowLeft/></button>
            <div className={`wa-avatar ${current.channel.toLowerCase()}`}>{current.channel === 'WHATSAPP' ? <MessageCircle/> : <Facebook/>}</div>
            <div className="grow"><h3>{current.customer_name || current.title || 'Client'}</h3><span>{channelName(current.channel)} · {current.language === 'mg' ? 'Malagasy' : 'Français'}</span></div>
            <div className={`wa-connection ${configured && canSend ? 'online' : 'offline'}`} title={configured && canSend ? 'Canal prêt' : 'Canal à configurer'}>
              {configured && canSend ? <Wifi/> : <WifiOff/>}<span>{configured && canSend ? 'Connecté' : 'Non connecté'}</span>
            </div>
            <label className="ai-switch" title="Activer ou mettre en pause les réponses automatiques">
              <input type="checkbox" checked={current.ai_enabled} disabled={toggle.isPending} onChange={event => toggle.mutate(event.target.checked)}/><i/><span><Bot/>IA {current.ai_enabled ? 'active' : 'en pause'}</span>
            </label>
          </header>

          {(!configured || !canSend) && <div className="wa-warning"><CircleAlert/><div><b>{channelName(current.channel)} n’est pas prêt pour l’envoi réel</b><span>Ajoutez l’identifiant et le jeton Meta, puis testez la connexion.</span></div><Link to="/integrations">Configurer</Link></div>}
          {current.automation_error && <div className="wa-warning error"><CircleAlert/><div><b>Dernière automatisation en erreur</b><span>{current.automation_error}</span></div></div>}

          <div className="wa-messages">
            <div className="wa-day">AUJOURD’HUI</div>
            {current.messages.map(message => <div key={message.id} className={`wa-message-row ${message.direction === 'OUT' ? 'out' : 'in'}`}>
              <div className={`wa-bubble ${message.is_ai_generated ? 'ai' : ''} ${message.status === 'FAILED' ? 'failed' : ''}`}>
                {message.is_ai_generated && <small><Sparkles/> SmartBiz AI</small>}
                {message.content_type && message.content_type !== 'TEXT' && <em>{message.content_type.replaceAll('_',' ')}</em>}
                <p>{message.body}</p>
                <footer><time>{timeLabel(message.created_at)}</time><MessageState message={message}/></footer>
                {message.status === 'FAILED' && message.id > 0 && <div className="wa-send-error"><span>{message.error_message || 'Envoi impossible'}</span><button type="button" disabled={retry.isPending} onClick={() => retry.mutate(message.id)}><RefreshCw/>Renvoyer</button></div>}
              </div>
            </div>)}
            <div ref={bottomRef}/>
          </div>

          {current.generated_order_id && <div className="wa-order-card"><ShoppingCart/><div><span>COMMANDE CRÉÉE PAR L’ASSISTANT</span><b>{current.generated_order_number}</b></div><Link to={`/orders?order=${current.generated_order_id}`}>Vérifier</Link></div>}

          <div className="wa-composer-zone">
            {composerError && <div className="wa-compose-error"><CircleAlert/><span>{composerError}</span>{(!configured || !canSend) && <Link to="/integrations">Configurer</Link>}</div>}
            <form className="wa-composer" onSubmit={event => {event.preventDefault(); submit();}}>
              <textarea
                ref={textRef}
                rows={1}
                value={text}
                onChange={event => {setText(event.target.value); setComposerError('');}}
                onKeyDown={event => {
                  if (event.key === 'Enter' && !event.shiftKey) {
                    event.preventDefault();
                    submit();
                  }
                }}
                placeholder={configured && canSend ? 'Écrire un message…' : `Écrivez puis configurez ${channelName(current.channel)} pour l’envoyer`}
              />
              <button type="submit" disabled={!text.trim() || send.isPending} aria-label="Envoyer le message" title="Envoyer">
                {send.isPending ? <LoaderCircle className="spin"/> : <Send/>}
              </button>
            </form>
            <span className="wa-composer-hint">Entrée pour envoyer · Maj + Entrée pour aller à la ligne</span>
          </div>
        </> : detail.isError ? <div className="wa-empty-chat"><CircleAlert/><h3>Conversation indisponible</h3><p>{apiError(detail.error)}</p><button className="btn btn-secondary" onClick={() => detail.refetch()}>Réessayer</button></div> : <div className="wa-empty-chat"><MessageCircle/><h3>Sélectionnez une conversation</h3><p>Les réponses automatiques suivent la langue du client.</p></div>}
      </section>

      <aside className="wa-context">
        {current && <>
          <div className="wa-customer-avatar"><UserRound/></div>
          <h3>{current.customer_name || 'Client sans identité'}</h3>
          <span>{current.customer_phone || current.external_thread_id || 'Identifiant Messenger'}</span>
          <div className="wa-context-grid">
            <div><Languages/><span>Langue</span><b>{current.language === 'mg' ? 'Malagasy' : 'Français'}</b></div>
            <div><Bot/><span>Mode</span><b>{current.ai_enabled ? 'Automatique' : 'Humain'}</b></div>
          </div>
          <div className="wa-context-block"><span>Canal</span><b>{channelName(current.channel)}</b><p>{configured && canSend ? 'Connexion prête pour les messages réels.' : 'Configuration Meta à terminer.'}</p></div>
          <div className="wa-context-block"><span>Dernière intention</span><b>{current.last_intent?.replaceAll('_',' ') || 'En analyse'}</b></div>
          <div className="wa-context-block"><span>Automatisation</span><p>Langue, stock, prix, négociation, commande et paiement sont gérés dans le même fil.</p></div>
          {current.generated_order_id ? <Link className="btn btn-primary full" to={`/orders?order=${current.generated_order_id}`}><ShoppingCart/>Voir la commande</Link> : <Link className="btn btn-secondary full" to="/new-order"><ShoppingCart/>Créer une commande</Link>}
        </>}
      </aside>
    </div>
  </div>;
}
