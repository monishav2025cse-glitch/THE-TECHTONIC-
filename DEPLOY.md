# Deploying ReverseMarket (Render)

Required project layout (your uploaded front-end files were empty, so these must be restored):

    app.py  schema.sql  requirements.txt  Procfile  render.yaml
    templates/login.html  templates/index.html  templates/provider.html
    static/css/<your css>  static/js/app.js

1. Push the folder to GitHub (the .gitignore keeps reversemarket.db and .env out).
2. Render -> New -> Blueprint -> pick the repo. render.yaml sets everything up
   (SECRET_KEY is generated, a 1 GB disk keeps SQLite data across deploys; disks need a paid instance).
3. Open /healthz to confirm it is running, then sign in with the demo accounts.

Env vars: REVERSEMARKET_ENV=production, SECRET_KEY, REVERSEMARKET_DB (path on the persistent disk).
