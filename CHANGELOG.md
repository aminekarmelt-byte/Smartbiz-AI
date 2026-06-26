# 5.2.1

- Correction du `package-lock.json` : suppression de l’URL npm privée inaccessible hors de l’environnement de développement.
- Le Dockerfile du frontend normalise automatiquement les anciennes URL Artifactory vers le registre public npm.
- Nettoyage des éventuelles configurations proxy npm avant `npm ci`.

# Changelog

## 5.2.0

- reconstruction responsive de la boîte de réception ;
- zone de composition maintenue visible et bouton d’envoi relié à l’API ;
- envoi optimiste, erreurs lisibles et action de renvoi ;
- séparation entre liste légère des conversations et détail chargé à l’ouverture ;
- page de configuration WhatsApp/Messenger avec identifiants, jetons masqués, diagnostic et désactivation ;
- ajout d’un mode de secours lorsque Celery ou Redis n’accepte pas la tâche ;
- détection renforcée du malagasy et du français, y compris pour les messages courts ;
- correction du `405 Method Not Allowed` qui empêchait la lecture des notifications ;
- lecture individuelle et globale des notifications testée ;
- boutons du livreur validés dans un navigateur réel ;
- corrections CSS sur les hauteurs, le défilement et les formulaires ;
- correction du compositeur mobile afin que le bouton Envoyer reste visible ;
- accès en lecture au résumé non secret des intégrations pour la caisse, sans autoriser la gestion des jetons ;
- 71 tests backend réussis ;
- contrôle TypeScript et compilation Vite réussis ;
- scénario Chromium de bout en bout réussi pour notifications, messagerie, intégrations, navigation et confirmation de livraison.

## 5.1.0

- boîte de réception inspirée de WhatsApp ;
- réception et envoi WhatsApp Cloud API et Messenger avec statuts ;
- vendeur IA automatique connecté au catalogue, au stock, aux commandes et au paiement ;
- page de paiement Papi et suivi du webhook ;
- code de livraison envoyé au client dans la conversation d’origine ;
- diagnostics Meta sécurisés ;
- 60 tests backend réussis.

## 5.0.0

- ajout du rôle Livreur ;
- livraison prépayée et paiement à la livraison ;
- remise des espèces et rapprochement par la caisse ;
- intégration WhatsApp Cloud API et Messenger prête à configurer ;
- moteur IA français–malagasy connecté au catalogue ;
- intégration Papi préparée.
