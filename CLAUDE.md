@AGENTS.md

## Claude Code
- Utilise le mode plan avant un changement qui touche plus de 3 fichiers, des migrations de base de données ou une API publique.
- Environnements Python de test Home Assistant : `/tmp` a un quota de 6,1 Go, et le saturer fait planter la session graphique. N'en garde qu'un par version de Home Assistant dans ton scratchpad et réutilise-le au lieu d'en recréer un. Supprime-le dès qu'il ne sert plus, au plus tard à la fin de la tâche. Ne touche jamais à ceux des autres sessions.
