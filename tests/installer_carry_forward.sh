#!/usr/bin/env bash
#
# Every installer setting that is still meaningful after the install must survive
# an upgrade (DAT-449). An upgrade runs unattended from a root cron job with no
# arguments, so a setting that is not carried forward is not "defaulted" -- it is
# SILENTLY REVERTED on a box somebody deliberately configured.
#
# This checks the two halves that have to agree:
#   1. the carry-forward block reads back everything agent.env persists
#   2. the one-shot flags are deliberately NOT carried forward
#
# Pure text analysis of install_template.sh, so it runs anywhere with no box, no
# root and no Docker. Run: bash tests/installer_carry_forward.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE="${HERE}/../install/install_template.sh"
fails=0

ok()   { printf '  ok   %s\n' "$1"; }
fail() { printf '  FAIL %s\n' "$1"; fails=$((fails + 1)); }

[ -f "${TEMPLATE}" ] || { echo "cannot find ${TEMPLATE}"; exit 2; }

# The env-file heredoc: what the installer persists.
persisted=$(awk '/^cat > "\$\{ENV_FILE\}"/,/^EOF$/' "${TEMPLATE}" \
            | grep -oE '^[A-Z][A-Z0-9_]*=' | tr -d '=' | sort -u)
# The carry-forward block: what it reads back.
carried=$(awk '/Preserve existing config on upgrade/,/^# ── Validate mode/' "${TEMPLATE}" \
          | grep -oE 'existing_env_var [A-Z][A-Z0-9_]*' | awk '{print $2}' | sort -u)

echo "== every persisted setting is read back on upgrade =="

# Values derived from the install itself rather than from operator intent. These
# describe the build being installed, not how this box was configured, so the NEW
# value must win -- carrying them forward would pin a box to its first version.
derived_regex='^DATAFYE_AGENT_(VERSION|CLI_PATH|WORKSPACE|DOCS_DIR|SAMPLES_DIR)$'

for key in ${persisted}; do
    if [[ "${key}" =~ ${derived_regex} ]]; then
        continue
    fi
    if grep -qx "${key}" <<< "${carried}"; then
        ok "${key} is carried forward"
    else
        fail "${key} is persisted but NEVER read back -- an upgrade silently reverts it"
    fi
done

echo "== the settings that bit us are specifically covered =="
for key in DATAFYE_AGENT_PINNED DATAFYE_ACCOUNTS_URL DATAFYE_AGENT_API_MCP_SERVER; do
    grep -qx "${key}" <<< "${persisted}" || fail "${key} is not persisted at all"
    grep -qx "${key}" <<< "${carried}"   || fail "${key} is not carried forward"
done
grep -qx DATAFYE_AGENT_PINNED <<< "${persisted}" \
  && grep -qx DATAFYE_AGENT_PINNED <<< "${carried}" \
  && ok "--pin survives a re-run (it used to silently un-pin a pinned box)"
grep -qx DATAFYE_ACCOUNTS_URL <<< "${carried}" \
  && ok "the accounts URL survives (its absence killed the foundry on every upgrade)"
grep -qx DATAFYE_AGENT_API_MCP_SERVER <<< "${carried}" \
  && ok "the MCP server choice survives (it is the switch back to npm, DAT-439)"
grep -q 'DATAFYE_AGENT_API_MCP_URL=' <(awk '/^cat > "\$\{ENV_FILE\}"/,/^EOF$/' "${TEMPLATE}") \
  && fail "agent.env pins DATAFYE_AGENT_API_MCP_URL, which overrides the MCP server switch"

echo "== the build token never reaches agent.env, a git remote or an image (DAT-561) =="
if grep -q 'DATAFYE_AGENT_GITHUB_TOKEN=' <(awk '/^cat > "\$\{ENV_FILE\}"/,/^EOF$/' "${TEMPLATE}"); then
    fail "agent.env carries the build token: it is the agent's EnvironmentFile, so every tool inherits it"
else
    ok "agent.env does not carry the build token"
fi
grep -q 'GITHUB_TOKEN=$(existing_install_token)' "${TEMPLATE}" \
  && ok "the build token is carried forward from the root-only file" \
  || fail "the build token is not carried forward from the root-only file (SNAPSHOT upgrades would lose private clones)"
grep -q 'GITHUB_TOKEN=$(existing_env_var DATAFYE_AGENT_GITHUB_TOKEN)' "${TEMPLATE}" \
  && ok "a token an older install left in agent.env is migrated once" \
  || fail "a token an older install left in agent.env is not migrated (the upgrade would drop it)"
grep -q "remote set-url origin" <(awk '/^clone_or_update_repo\(\)/,/^}/' "${TEMPLATE}") \
  && grep -qF "sed -E 's#^(https?://)[^/@]*@#" "${TEMPLATE}" \
  && ok "every clone's origin is reset to the credential-free URL" \
  || fail "a clone keeps a token-bearing URL as its origin remote"
amic=$(awk '/^if \[ "\$AMI_CLEANUP" = true \]; then/,/^fi$/' "${TEMPLATE}" | tail -n +1)
grep -q 'rm -f "${INSTALL_TOKEN_FILE}"' <<< "${amic}" \
  && ok "--ami-cleanup deletes the build token" || fail "--ami-cleanup leaves the build token"
grep -q 'AMI cleanup refused: a secret would ship in the image' <<< "${amic}" \
  && ok "--ami-cleanup fails the bake when a secret survives" || fail "--ami-cleanup does not fail on a surviving secret"

echo "== the image carries no SSH private key or build-time login (DAT-557) =="
# Run the template's own two SSH loops against a fake root: the cleanup, then the leak
# check. Only the directory list is rewritten, so the loops tested are the ones shipped.
ssh_loops=$(awk '/for _ssh in \/root\/.ssh \/home\/\*\/.ssh; do/,/^    done$/' <<< "${amic}")
[ "$(grep -c 'for _ssh in' <<< "${ssh_loops}")" -eq 2 ] \
  && ok "--ami-cleanup has the SSH cleanup and the SSH leak check" \
  || fail "--ami-cleanup is missing the SSH cleanup or the SSH leak check"
fake=$(mktemp -d)
run_ssh_loops() {  # $1 = a fake root; prints the leaks
    local root="$1"
    local body="${ssh_loops//\/root\/.ssh \/home\/\*\/.ssh/${root}/root/.ssh ${root}/home/*/.ssh}"
    bash -c "_leaks=''; ${body}
echo \"\${_leaks}\""
}
key='-----BEGIN OPENSSH PRIVATE KEY-----'
mkdir -p "${fake}/root/.ssh" "${fake}/home/rumi/.ssh" "${fake}/home/datafye/.ssh"
printf '%s\nx\n' "${key}" > "${fake}/home/rumi/.ssh/id_rsa"
echo 'ssh-rsa AAAA rumi@base' > "${fake}/home/rumi/.ssh/id_rsa.pub"
printf 'ssh-rsa AAAAfleet rumi-fleet\nssh-rsa AAAApk packer_6a1b2c3d-0000-4e5f-8a9b-0c1d2e3f4a5b\n' > "${fake}/home/rumi/.ssh/authorized_keys"
printf 'ssh-rsa AAAApk packer_6a1b2c3d-0000-4e5f-8a9b-0c1d2e3f4a5b\n' > "${fake}/root/.ssh/authorized_keys"
leaks=$(run_ssh_loops "${fake}")
[ ! -e "${fake}/home/rumi/.ssh/id_rsa" ] && [ ! -e "${fake}/home/rumi/.ssh/id_rsa.pub" ] \
  && ok "id_rsa and id_rsa.pub are deleted" || fail "id_rsa survives --ami-cleanup"
! grep -q packer_ "${fake}/home/rumi/.ssh/authorized_keys" "${fake}/root/.ssh/authorized_keys" \
  && ok "Packer's authorized_keys lines are removed for rumi and root" || fail "a packer_ line survives"
grep -q 'rumi-fleet' "${fake}/home/rumi/.ssh/authorized_keys" \
  && ok "the other authorized_keys lines are kept" || fail "the cleanup removed a key Rumi needs"
[ -z "${leaks// /}" ] && ok "a cleaned image passes the leak check" || fail "a cleaned image is refused:${leaks}"
printf '%s\nx\n' "${key}" > "${fake}/home/datafye/.ssh/id_ed25519"
echo 'ssh-rsa AAAApk packer_late' >> "${fake}/root/.ssh/authorized_keys"
# The leak check alone this time, so nothing deletes what it should catch.
check_only=$(awk '/DAT-557: any private key/{f=1} f' <<< "${amic}" | awk '/for _ssh in/,/^    done$/')
check_only="${check_only//\/root\/.ssh \/home\/\*\/.ssh/${fake}/root/.ssh ${fake}/home/*/.ssh}"
leaks=$(bash -c "_leaks=''; ${check_only}
echo \"\${_leaks}\"")
grep -q "${fake}/home/datafye/.ssh/id_ed25519" <<< "${leaks}" \
  && ok "a private key of any other name fails the bake" || fail "an unknown private key is not caught: ${leaks}"
grep -q "${fake}/root/.ssh/authorized_keys:packer_" <<< "${leaks}" \
  && ok "a surviving packer_ line fails the bake" || fail "a surviving packer_ line is not caught: ${leaks}"
grep -q -- '-----BEGIN' <<< "${leaks}" \
  && fail "the leak check prints key material" || ok "the leak check names files only, never key material"
rm -rf "${fake}"
grep -q 'default *= *"ami-03d098d2931d8e2be"' "${HERE}/../install/packer/agent-hosted.pkr.hcl" \
  && ok "the bake starts from Rumi worker v3" || fail "the bake does not start from Rumi worker v3"
grep -q 'default *= *"ami-007009ba912f34d31"' "${HERE}/../install/packer/agent-hosted.pkr.hcl" \
  && fail "the bake still defaults to Rumi worker v1" || ok "the bake no longer defaults to v1"

echo "== a flag that exists must be persisted, or be a deliberate one-shot =="
# Flags about THIS invocation only. Carrying them forward would re-apply an
# instruction the operator gave once: --agent-source in particular would re-seed
# the agent tree from a local checkout on every later upgrade, overriding the
# version being installed.
oneshot='--force|--ami-cleanup|--version|--agent-source|--mode|--dns|--port|--pin|--github-token|--accounts-url|--mcp-server'
for flag in $(grep -oE '^\s+--[a-z-]+\)' "${TEMPLATE}" | tr -d ' )' | sort -u); do
    if [[ "${flag}" =~ ^(${oneshot})$ ]]; then
        ok "${flag} is accounted for"
    else
        fail "${flag} is a new flag that this test does not know about -- persist it or declare it one-shot"
    fi
done

echo "== sudo drops the environment, so step 11 must hand the URL over =="
if grep -q 'sudo -u datafye ${ACCOUNTS_URL:+DATAFYE_ACCOUNTS_URL=' "${TEMPLATE}"; then
    ok "the foundry upgrade is given DATAFYE_ACCOUNTS_URL explicitly"
else
    fail "the foundry upgrade does not pass DATAFYE_ACCOUNTS_URL -- persisting it achieves nothing"
fi

echo
if [ "${fails}" -eq 0 ]; then
    echo "PASS"
else
    echo "FAIL: ${fails} problem(s)"
fi
exit $(( fails > 0 ))
