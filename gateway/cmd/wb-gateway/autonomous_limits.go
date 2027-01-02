package main

import (
	"encoding/json"
	"strings"
	"time"
	"workbuddy2api-hub/wb-gateway/internal/dispatch"
)

type dailyGuard struct {
	tokens, model, credits int64
}

func (p *deepPolicy) modelDailyLimitFor(model string) (int64, bool) {
	if len(p.modelDailyOverrides) == 0 || model == "" {
		return 0, false
	}
	if v, ok := p.modelDailyOverrides[model]; ok && v > 0 {
		return v, true
	}
	lowered := strings.ToLower(strings.TrimSpace(model))
	for k, v := range p.modelDailyOverrides {
		if strings.ToLower(strings.TrimSpace(k)) == lowered && v > 0 {
			return v, true
		}
	}
	return 0, false
}

func (p *deepPolicy) localLimits(raw []byte) error {
	var s struct {
		Storage     string                                `json:"usage_storage"`
		Beijing     bool                                  `json:"stats_tz_beijing"`
		Limits      map[string]map[string]json.RawMessage `json:"limits"`
		ModelLimits map[string]int64                      `json:"model_daily_token_limits"`
	}
	// Ignore unrelated settings such as fractional reserve credit values.
	var top map[string]json.RawMessage
	if json.Unmarshal(raw, &top) != nil || json.Unmarshal(raw, &s) != nil {
		return errDiskPolicy
	}
	if s.Storage != "" && s.Storage != "sqlite" {
		return errDiskPolicy
	}
	if s.Beijing {
		p.zone = time.FixedZone("UTC+8", 8*3600)
	}
	for _, realm := range []string{"intl", "cn"} {
		var g dailyGuard
		for name, dest := range map[string]*int64{"daily_token_limit": &g.tokens, "daily_credit_limit": &g.credits, "model_daily_token_limit": &g.model} {
			scopes := s.Limits[name]
			for _, value := range []json.RawMessage{scopes[realm], scopes["global"], top[name]} {
				if len(value) == 0 || string(value) == "null" {
					continue
				}
				if json.Unmarshal(value, dest) != nil || *dest < 0 {
					return errDiskPolicy
				}
				break
			}
		}
		if g != (dailyGuard{}) {
			if p.daily == nil {
				p.daily = map[string]dailyGuard{}
			}
			p.daily[realm] = g
		}
	}
	if len(s.ModelLimits) > 0 {
		for k, v := range s.ModelLimits {
			mid := strings.TrimSpace(k)
			if mid == "" || len(mid) > 128 || v < 0 {
				return errDiskPolicy
			}
			if v == 0 {
				continue
			}
			if p.modelDailyOverrides == nil {
				p.modelDailyOverrides = map[string]int64{}
			}
			p.modelDailyOverrides[mid] = v
		}
	}
	return nil
}
func (p *deepPolicy) dayStart(now time.Time) int64 {
	if p.Since != 0 {
		return p.Since
	}
	if p.zone != nil {
		now = now.In(p.zone)
	}
	return time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, now.Location()).Unix()
}

func (d *deepEngine) dailyAllowed(p *deepPolicy, accounts []dispatch.Account, model string) ([]dispatch.Account, error) {
	if len(p.daily) == 0 && len(p.modelDailyOverrides) == 0 {
		return accounts, nil
	}
	usage, err := d.store.DailyAccounts(p.dayStart(time.Now()), model)
	if err != nil {
		return nil, err
	}
	overrideModelLimit, hasOverride := p.modelDailyLimitFor(model)
	out := make([]dispatch.Account, 0, len(accounts))
	for _, a := range accounts {
		guard := p.daily[a.Realm]
		u := usage[a.UID]
		free := isFreeModelPolicyRealm(p, model, a.Realm)
		modelLimit := guard.model
		if hasOverride {
			modelLimit = overrideModelLimit
		}
		if guard.tokens > 0 && u.Tokens >= guard.tokens || !free && guard.credits > 0 && u.Credit >= float64(guard.credits) || modelLimit > 0 && u.ModelTokens >= modelLimit {
			continue
		}
		out = append(out, a)
	}
	return out, nil
}
