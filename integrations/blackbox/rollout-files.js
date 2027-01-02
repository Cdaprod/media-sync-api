// Guarded rollout of the existing bridge only. Run on CDA-MACBOOK with Node.
// Usage: node rollout-files.js capture|deploy|rollback protected-stage candidate-image-id
const fs = require('fs');
const cp = require('child_process');
const path = require('path');
const [mode, stage, candidateId] = process.argv.slice(2);
const docker = '/Applications/Docker.app/Contents/Resources/bin/docker';
const container = 'blackbox-companion-blackbox-bridge-1';
const baseId = 'sha256:2f45d9b1b94e4722105ea8e1f926cb235a0f3247cc309fc9da350815452d180f';
const candidate = 'blackbox-companion-bridge:media-files-01-de57199-v2';
const upgraded = 'blackbox-companion-bridge:media-files-01-de57199-v3';
const priorCandidateId = 'sha256:32ce21a0f32ea5f851bc30207ecd03caab20a30126ddab34e8589bec1c2d0c98';
const artworkCandidate = 'blackbox-companion-bridge:media-files-01-de57199-v4';
const clipCandidateId = 'sha256:293f772d7d52af1c19ca49a536060fea5112ad24a21c7f4496b4adc37a740bc3';
const stateFile = path.join(stage, 'base.json');
const overlay = path.join(stage, 'release-v2.yaml');
const sleep = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
function run(args, env) {
  const r = cp.spawnSync(docker, args, {env, encoding:'utf8', maxBuffer:16000000, timeout:600000});
  if (r.status !== 0) throw Error('Docker operation failed');
  return r.stdout.trim();
}
const inspect = () => JSON.parse(run(['inspect',container]))[0];
function stable(v) {
  if (Array.isArray(v)) return v.map(stable);
  if (v && typeof v === 'object') return Object.fromEntries(Object.keys(v).sort().map(k=>[k,stable(v[k])]));
  return v;
}
function settings(i, state) {
  const env = {...process.env};
  for (const entry of i.Config.Env) {
    const n=entry.indexOf('='), key=entry.slice(0,n);
    if (!key.startsWith('BLACKBOX_FILES_')) env[key]=entry.slice(n+1);
  }
  env.COMPANION_BRIDGE_IMAGE = state.image;
  env.BLACKBOX_PMR_HOST_DIR = i.Mounts.find(m=>m.Destination==='/var/lib/blackbox-durable').Source;
  const caddy=run(['ps','-q','--filter','label=com.docker.compose.project=blackbox-companion',
    '--filter','label=com.docker.compose.service=caddy']);
  env.COMPANION_DASHBOARD_IMAGE=JSON.parse(run(['inspect',caddy]))[0].Config.Image;
  return env;
}
function compose(state, extra=[]) {
  return ['compose','--project-directory',state.directory,'-p','blackbox-companion',
    ...state.files.flatMap(f=>['-f',f]),...extra.flatMap(f=>['-f',f])];
}
function service(args, env) {
  return JSON.parse(run([...args,'config','--format','json'],env)).services['blackbox-bridge'];
}
function normalized(s) {
  s=JSON.parse(JSON.stringify(s));
  delete s.image; delete s.env_file;
  for (const k of Object.keys(s.environment||{})) if (k.startsWith('BLACKBOX_FILES_')) delete s.environment[k];
  return JSON.stringify(stable(s));
}
function waitHealthy() {
  for (let n=0;n<90;n++) {
    try { if (inspect().State.Health?.Status==='healthy') return; } catch {}
    sleep(2000);
  }
  throw Error('Bridge health timeout');
}
function up(state, env, extra) {
  run([...compose(state,extra),'up','-d','--no-deps','--no-build','--pull','never','blackbox-bridge'],env);
}
try {
  const i=inspect();
  if (mode==='capture') {
    if (i.Image!==baseId) throw Error('Unexpected live image');
    const state={image:i.Config.Image, imageId:i.Image,
      directory:i.Config.Labels['com.docker.compose.project.working_dir'],
      files:i.Config.Labels['com.docker.compose.project.config_files'].split(',')};
    const env=settings(i,state), cfg=service(compose(state),env);
    const live=Object.fromEntries(i.Config.Env.map(e=>{const n=e.indexOf('=');return [e.slice(0,n),e.slice(n+1)]}));
    if (Object.entries(cfg.environment||{}).some(([k,v])=>live[k]!==String(v))
        || (cfg.volumes||[]).some(v=>!i.Mounts.some(m=>m.Destination===v.target && (v.type!=='bind'||m.Source===v.source))))
      throw Error('Existing configuration differs');
    fs.writeFileSync(stateFile,JSON.stringify(state),{flag:'wx',mode:0o600});
    console.log(JSON.stringify({captured:true,files:state.files.length}));
  } else {
    const state=JSON.parse(fs.readFileSync(stateFile,'utf8')), env=settings(i,state);
    if (mode==='rollback') {
      if (i.Image!==candidateId) throw Error('Unexpected image; rollback refused');
      up(state,env,[]); waitHealthy();
      console.log(JSON.stringify({rolledBack:true}));
    } else if (mode==='deploy' || mode==='upgrade' || mode==='upgrade-artwork') {
      const artwork = mode==='upgrade-artwork', upgrade = mode!=='deploy';
      const target = artwork ? artworkCandidate : upgrade ? upgraded : candidate;
      const previousOverlay = artwork ? [path.join(stage,'release-v3.yaml')] : upgrade ? [overlay] : [];
      const nextOverlay = artwork ? [path.join(stage,'release-v4.yaml')] : upgrade ? [path.join(stage,'release-v3.yaml')] : [overlay];
      if (i.Image!==(artwork ? clipCandidateId : upgrade ? priorCandidateId : state.imageId) || state.imageId!==baseId
          || JSON.parse(run(['image','inspect',target]))[0].Id!==candidateId)
        throw Error('Image identity mismatch');
      const activity=run(['exec',container,'python','-c',
        "import sqlite3; c=sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro',uri=True); t={r[0] for r in c.execute(\"select name from sqlite_master where type='table'\")}; print(sum(c.execute(\"select count(*) from \"+n+\" where state in ('active','running','queued','claimed','executing')\").fetchone()[0] for n in ('media_analysis','render_jobs','acquisition_leases') if n in t))"]);
      if (Number(activity)!==0) throw Error('Active work prevents rollout');
      const before=service(compose(state,previousOverlay),env), after=service(compose(state,nextOverlay),env);
      if (normalized(before)!==normalized(after) || after.image!==target)
        throw Error('Release changes exceed image and scoped source configuration');
      let attempted=false;
      try {
        attempted=true; up(state,env,nextOverlay); waitHealthy();
        if (upgrade) {
          const count=run(['exec',container,'python','-c',
            "import sqlite3; c=sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro',uri=True); print(c.execute(\"select count(*) from media_assets where source='desktop_filesystem'\").fetchone()[0])"]);
          if (Number(count)<74) throw Error('Registered source count changed');
          console.log(JSON.stringify({upgraded:true,registered:Number(count)})); process.exit(0);
        }
        for (let n=0;n<90;n++) {
          const count=run(['exec',container,'python','-c',
            "import sqlite3; c=sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro',uri=True); print(c.execute(\"select count(*) from media_assets where source='desktop_filesystem'\").fetchone()[0])"]);
          if (Number(count)>=74) {
            const code=fs.readFileSync(path.join(stage,'verify-live-files.py'),'utf8');
            const evidence=JSON.parse(run(['exec',container,'python','-c',code]));
            if (evidence.counts.registered<74 || evidence.counts.searchable!==evidence.counts.registered
                || evidence.counts.range_verified!==evidence.counts.registered
                || evidence.counts.intelligence_metadata_ready!==evidence.counts.registered
                || evidence.decoded_frames!==1 || !evidence.mixed_live_metadata_preflight)
              throw Error('Live qualification failed');
            fs.writeFileSync(path.join(stage,'evidence.json'),JSON.stringify(evidence),{mode:0o600,flag:'wx'});
            console.log(JSON.stringify(evidence)); process.exit(0);
          }
          sleep(10000);
        }
        throw Error('Discovery timeout');
      } catch (e) {
        if (attempted) { up(state,env,previousOverlay); waitHealthy(); }
        throw Error('Rollout failed; previous bridge restored');
      }
    } else throw Error('Unknown mode');
  }
} catch (e) {
  console.error(e.message); process.exit(1);
}
