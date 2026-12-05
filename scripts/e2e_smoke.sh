#!/usr/bin/env bash
# 对已启动的复盘服务做端到端冒烟：载入样例 -> 定序核对 -> 补交待校验期间用原记录
# -> 校验通过后合并收紧 -> 矛盾补交被拦截并保留结论。
# 用法：BASE_URL=http://127.0.0.1:8000 bash scripts/e2e_smoke.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
JAR="$(mktemp)"
trap 'rm -f "$JAR"' EXIT
pass=0; fail=0

check() { # description expected actual
  local desc="$1" expected="$2" actual="$3"
  if [ "$expected" == "$actual" ]; then
    echo "  PASS  $desc => $actual"
    pass=$((pass + 1))
  else
    echo "  FAIL  $desc (期望 $expected, 实际 $actual)"
    fail=$((fail + 1))
  fi
}

echo "== 0. 页面与静态资源 =="
code=$(curl -sS -o /tmp/e2e_index.html -w '%{http_code}' "$BASE_URL/")
check "首页 HTTP 200" "200" "$code"
grep -q "跨主机时钟复盘台" /tmp/e2e_index.html && check "首页含标题" "yes" "yes" || check "首页含标题" "yes" "no"
code=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE_URL/static/app.js")
check "app.js HTTP 200" "200" "$code"
code=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE_URL/static/styles.css")
check "styles.css HTTP 200" "200" "$code"

echo "== 1. 健康检查 =="
curl -sS "$BASE_URL/api/health" | jq -e '.ok == true' >/dev/null && check "health.ok" "true" "true" || check "health.ok" "true" "false"

echo "== 2. 载入主样例（cookie 会话 + wid 头） =="
LOAD=$(curl -sS -c "$JAR" -b "$JAR" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"incident"}')
WID=$(echo "$LOAD" | jq -r '.wid')
[ -n "$WID" ] && [ "$WID" != "null" ] && check "返回 wid" "present" "present" || check "返回 wid" "present" "missing"
H=(-H "X-Workspace-Id: $WID" -H 'Content-Type: application/json')

echo "== 3. 头条事件对定序（A=网关重试, B=下游断连） =="
CHK=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "结论码" "strict_b_before_a" "$(echo "$CHK" | jq -r '.result.status')"
check "真实差下界" "-1050" "$(echo "$CHK" | jq -r '.result.true_diff_range[0]')"
check "真实差上界" "-930" "$(echo "$CHK" | jq -r '.result.true_diff_range[1]')"
check "当前依据" "original" "$(echo "$CHK" | jq -r '.using')"

echo "== 4. 歧义对与缺证对 =="
CHK2=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-reconnect-01"}')
check "同时零区间->无法判定" "undetermined" "$(echo "$CHK2" | jq -r '.result.status')"
CHK3=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-billing-job-01"}')
check "无探测连通->缺证" "missing_evidence" "$(echo "$CHK3" | jq -r '.result.status')"

echo "== 5. 补交一致探测：待校验期间仍用原记录 =="
SUP=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_ok"}')
BID=$(echo "$SUP" | jq -r '.batch.id')
check "补交批次状态" "pending" "$(echo "$SUP" | jq -r '.batch.status')"
CHK_PENDING=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "待校验期间范围不变(下界)" "-1050" "$(echo "$CHK_PENDING" | jq -r '.result.true_diff_range[0]')"
check "待校验期间 pending 批次计数" "1" "$(echo "$CHK_PENDING" | jq -r '.pending_batches | length')"

echo "== 6. 执行校验 -> 通过并合并 -> 范围收紧 =="
VER=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements/$BID/verify" -d '{}')
check "校验结果" "verified" "$(echo "$VER" | jq -r '.batch.status')"
CHK_MERGED=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "合并后结论码" "strict_b_before_a" "$(echo "$CHK_MERGED" | jq -r '.result.status')"
check "合并后收紧下界" "-1010" "$(echo "$CHK_MERGED" | jq -r '.result.true_diff_range[0]')"
check "合并后收紧上界" "-988" "$(echo "$CHK_MERGED" | jq -r '.result.true_diff_range[1]')"
check "当前依据" "merged" "$(echo "$CHK_MERGED" | jq -r '.using')"

echo "== 7. 矛盾补交：校验拦截、列出冲突探测、原结论保留 =="
SUPBAD=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_bad"}')
BID_BAD=$(echo "$SUPBAD" | jq -r '.batch.id')
VERBAD=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/supplements/$BID_BAD/verify" -d '{}')
check "矛盾批次状态" "rejected" "$(echo "$VERBAD" | jq -r '.batch.status')"
check "冲突组数量" "1" "$(echo "$VERBAD" | jq -r '.batch.verification.conflicts | length')"
if echo "$VERBAD" | jq -e '.batch.verification.conflicts[0].probe_ids | any(. == "probe-gw-ds-conflict")' >/dev/null; then
  check "冲突含补交探测" "true" "true"
else
  check "冲突含补交探测" "true" "false: $(echo "$VERBAD" | jq -c '.batch.verification.conflicts[0].probe_ids')"
fi
CHK_AFTER_BAD=$(curl -sS -b "$JAR" "${H[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "被拒矛盾不影响已合并的一致补交(下界)" "-1010" "$(echo "$CHK_AFTER_BAD" | jq -r '.result.true_diff_range[0]')"

echo "== 8. 全新工作区直接补交矛盾样例 -> 保留原始两跳结论 =="
JAR2="$(mktemp)"
LOAD2=$(curl -sS -c "$JAR2" -b "$JAR2" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"incident"}')
WID2=$(echo "$LOAD2" | jq -r '.wid')
H2=(-H "X-Workspace-Id: $WID2" -H 'Content-Type: application/json')
SUPBAD2=$(curl -sS -b "$JAR2" "${H2[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_bad"}')
BID_BAD2=$(echo "$SUPBAD2" | jq -r '.batch.id')
curl -sS -b "$JAR2" "${H2[@]}" -X POST "$BASE_URL/api/supplements/$BID_BAD2/verify" -d '{}' >/dev/null
CHK_PRESERVE=$(curl -sS -b "$JAR2" "${H2[@]}" -X POST "$BASE_URL/api/check" \
  -d '{"event_a":"evt-gw-retry-01","event_b":"evt-ds-disconnect-01"}')
check "矛盾拦截后保留原结论下界" "-1050" "$(echo "$CHK_PRESERVE" | jq -r '.result.true_diff_range[0]')"
check "矛盾拦截后保留原结论上界" "-930" "$(echo "$CHK_PRESERVE" | jq -r '.result.true_diff_range[1]')"
rm -f "$JAR2"

echo "== 9. ⑤ 同接口日志配对：样例歧义 -> 补交收紧 -> 撤下重算 -> 重新生效 =="
grep -q 'id="pairingCard"' /tmp/e2e_index.html && check "首页含配对区块" "yes" "yes" || check "首页含配对区块" "yes" "no"
curl -sS "$BASE_URL/static/app.js" | grep -q "/api/pairing/solve" && check "app.js 含配对接口" "yes" "yes" || check "app.js 含配对接口" "yes" "no"

JARP="$(mktemp)"
PLOAD=$(curl -sS -c "$JARP" -b "$JARP" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"pairing"}')
PWID=$(echo "$PLOAD" | jq -r '.wid')
[ -n "$PWID" ] && [ "$PWID" != "null" ] && check "配对样例返回 wid" "present" "present" || check "配对样例返回 wid" "present" "missing"
PH=(-H "X-Workspace-Id: $PWID" -H 'Content-Type: application/json')
PAIR_BODY=$(echo "$PLOAD" | jq -c '.workspace.pairing_defaults')
check "配对默认每侧 6 条" "6" "$(echo "$PAIR_BODY" | jq -r '.forward_ids | length')"

PSOLVE=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/pairing/solve" -d "$PAIR_BODY")
check "宽证据配对状态" "ok" "$(echo "$PSOLVE" | jq -r '.result.status')"
check "宽证据共享偏差下界" "60" "$(echo "$PSOLVE" | jq -r '.result.skew_range_ms[0]')"
check "宽证据共享偏差上界" "180" "$(echo "$PSOLVE" | jq -r '.result.skew_range_ms[1]')"
check "最多可配对数" "4" "$(echo "$PSOLVE" | jq -r '.result.max_pairs')"
check "宽证据已确认对数(歧义)" "2" "$(echo "$PSOLVE" | jq -r '.result.confirmed_count')"
if echo "$PSOLVE" | jq -e '.result.confirmed_pairs | map(.forward_id+"<->"+.receive_id) | any(. == "log-gw-pay-fwd-01<->log-ds-pay-recv-01") and any(. == "log-gw-pay-fwd-02<->log-ds-pay-recv-02")' >/dev/null; then
  check "宽证据确认锚点对" "true" "true"
else
  check "宽证据确认锚点对" "true" "false: $(echo "$PSOLVE" | jq -c '.result.confirmed_pairs[] | {f:.forward_id,r:.receive_id}')"
fi
# K2,2 歧义块：交叉配法出现在确定性最大配法中，且其公共偏差交集为空
check "歧义块交叉配法入选(条数)" "1" "$(echo "$PSOLVE" | jq -r '[.result.matching[] | select(.forward_id=="log-gw-pay-fwd-03" and .receive_id=="log-ds-pay-recv-04")] | length')"
check "宽证据交叉配法无公共δ" "null" "$(echo "$PSOLVE" | jq -r '.result.canonical_common_skew_ms')"

# 提交一致直连补交（待校验期间配对不变）
PSUP=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/supplements" -d '{"sample":"supplement_ok"}')
PBID=$(echo "$PSUP" | jq -r '.batch.id')
check "配对工作区补交批次 pending" "pending" "$(echo "$PSUP" | jq -r '.batch.status')"
PPENDING=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/pairing/solve" -d "$PAIR_BODY")
check "待校验期间确认数仍为 2" "2" "$(echo "$PPENDING" | jq -r '.result.confirmed_count')"

# 校验生效 -> 紧区间，歧义消解为 4 对全确认
PVER=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/supplements/$PBID/verify" -d '{}')
check "配对补交校验通过" "verified" "$(echo "$PVER" | jq -r '.batch.status')"
PTIGHT=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/pairing/solve" -d "$PAIR_BODY")
check "紧证据偏差下界" "118" "$(echo "$PTIGHT" | jq -r '.result.skew_range_ms[0]')"
check "紧证据偏差上界" "140" "$(echo "$PTIGHT" | jq -r '.result.skew_range_ms[1]')"
check "收紧后最多配对数" "4" "$(echo "$PTIGHT" | jq -r '.result.max_pairs')"
check "收紧后已确认对数" "4" "$(echo "$PTIGHT" | jq -r '.result.confirmed_count')"
if echo "$PTIGHT" | jq -e '.result.confirmed_pairs | length == 4 and (map(.forward_id+"<->"+.receive_id) | sort) == ["log-gw-pay-fwd-01<->log-ds-pay-recv-01","log-gw-pay-fwd-02<->log-ds-pay-recv-02","log-gw-pay-fwd-03<->log-ds-pay-recv-03","log-gw-pay-fwd-04<->log-ds-pay-recv-04"]' >/dev/null; then
  check "收紧后四对直连全部确认" "true" "true"
else
  check "收紧后四对直连全部确认" "true" "false: $(echo "$PTIGHT" | jq -c '[.result.confirmed_pairs[] | .forward_id+"<->"+.receive_id]')"
fi
check "紧配法公共δ区间" "118" "$(echo "$PTIGHT" | jq -r '.result.canonical_common_skew_ms[0]')"

# 撤下生效批次 -> 按旧证据重算回 2 对确认
PWD=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/supplements/$PBID/withdraw" -d '{}')
check "撤下接口状态" "withdrawn" "$(echo "$PWD" | jq -r '.batch.status')"
check "撤下后有效探测不含直连" "false" "$(echo "$PWD" | jq -r '.workspace.effective_probe_ids | any(. == "probe-gw-ds-direct-ok")')"
PWIDE=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/pairing/solve" -d "$PAIR_BODY")
check "撤下后偏差下界恢复" "60" "$(echo "$PWIDE" | jq -r '.result.skew_range_ms[0]')"
check "撤下后确认数恢复" "2" "$(echo "$PWIDE" | jq -r '.result.confirmed_count')"

# 重新生效 -> 再次收紧
PRACT=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/supplements/$PBID/reactivate" -d '{}')
check "重新生效状态" "verified" "$(echo "$PRACT" | jq -r '.batch.status')"
PAGAIN=$(curl -sS -b "$JARP" "${PH[@]}" -X POST "$BASE_URL/api/pairing/solve" -d "$PAIR_BODY")
check "重新生效后确认数" "4" "$(echo "$PAGAIN" | jq -r '.result.confirmed_count')"
rm -f "$JARP"

echo "== 10. 配对证据异常样例：矛盾清空 / 缺证清空 =="
for PSAMPLE in pairing_conflict pairing_noprobe; do
  JARX="$(mktemp)"
  PXLOAD=$(curl -sS -c "$JARX" -b "$JARX" -X POST "$BASE_URL/api/workspace/load" \
    -H 'Content-Type: application/json' -d "{\"sample\":\"$PSAMPLE\"}")
  PWIDX=$(echo "$PXLOAD" | jq -r '.wid')
  PXBODY=$(echo "$PXLOAD" | jq -c '.workspace.pairing_defaults')
  PXSOLVE=$(curl -sS -b "$JARX" -H "X-Workspace-Id: $PWIDX" -H 'Content-Type: application/json' \
    -X POST "$BASE_URL/api/pairing/solve" -d "$PXBODY")
  if [ "$PSAMPLE" == "pairing_conflict" ]; then
    check "矛盾样例状态" "conflict" "$(echo "$PXSOLVE" | jq -r '.result.status')"
    check "矛盾样例清空配对数" "0" "$(echo "$PXSOLVE" | jq -r '.result.max_pairs')"
    check "矛盾样例含冲突探测" "true" "$(echo "$PXSOLVE" | jq -r '.result.conflicts[0].probe_ids | any(. == "probe-gw-ds-conflict")')"
  else
    check "缺证样例状态" "missing_evidence" "$(echo "$PXSOLVE" | jq -r '.result.status')"
    check "缺证样例清空配对数" "0" "$(echo "$PXSOLVE" | jq -r '.result.max_pairs')"
    check "缺证样例说明原因" "true" "$(echo "$PXSOLVE" | jq -r '.result.message | length > 20')"
  fi
  rm -f "$JARX"
done

echo "== 11. 配对接口输入校验 =="
JARV="$(mktemp)"
PVLOAD=$(curl -sS -c "$JARV" -b "$JARV" -X POST "$BASE_URL/api/workspace/load" \
  -H 'Content-Type: application/json' -d '{"sample":"pairing"}')
PWIDV=$(echo "$PVLOAD" | jq -r '.wid')
PHV=(-H "X-Workspace-Id: $PWIDV" -H 'Content-Type: application/json')
PVBODY=$(echo "$PVLOAD" | jq -c '.workspace.pairing_defaults')
CODE=$(curl -sS -o /tmp/pv_cap.json -w '%{http_code}' -b "$JARV" "${PHV[@]}" -X POST "$BASE_URL/api/pairing/solve" \
  -d "$(echo "$PVBODY" | jq -c '.forward_ids=[range(13)|"x"+tostring]')")
check "每边超 12 条 HTTP 400" "400" "$CODE"
CODE=$(curl -sS -o /tmp/pv_range.json -w '%{http_code}' -b "$JARV" "${PHV[@]}" -X POST "$BASE_URL/api/pairing/solve" \
  -d "$(echo "$PVBODY" | jq -c '.latency_low=300 | .latency_high=100')")
check "耗时范围倒置 HTTP 400" "400" "$CODE"
CODE=$(curl -sS -o /tmp/pv_unknown.json -w '%{http_code}' -b "$JARV" "${PHV[@]}" -X POST "$BASE_URL/api/pairing/solve" \
  -d "$(echo "$PVBODY" | jq -c '.forward_ids=["does-not-exist"]')")
check "未知日志 HTTP 400" "400" "$CODE"
CODE=$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$BASE_URL/api/pairing/solve" \
  -H 'Content-Type: application/json' -d '{"forward_ids":["a"],"receive_ids":["b"],"latency_low":0,"latency_high":10}')
check "无工作区 HTTP 404" "404" "$CODE"
rm -f "$JARV"

echo
echo "E2E 结果：PASS=$pass FAIL=$fail"
[ "$fail" -eq 0 ]
