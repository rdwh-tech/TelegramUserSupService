// Package richtext implements the flat md1 subset shared by preview and delivery.
package richtext

import (
	"encoding/json"
	"errors"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf16"
	"unicode/utf8"
)

var ErrInvalid = errors.New("invalid rich text")

type Problem struct {
	Code          string
	Limit, Actual int
}

func (p *Problem) Error() string { return p.Code }

type Entity struct {
	Type   string `json:"type"`
	Offset int    `json:"offset"`
	Length int    `json:"length"`
	URL    string `json:"url,omitempty"`
}
type Document struct {
	Text     string   `json:"text"`
	Entities []Entity `json:"entities"`
	Source   *string  `json:"-"`
}

func (d Document) JSON() json.RawMessage {
	// Entity contains only strings and integers.
	data, _ := json.Marshal(d.Entities)
	return data
}
func Editable(visible string, source *string) (string, string) {
	if source != nil {
		return *source, "md1"
	}
	return visible, "plain"
}

const escape = `\\[\\*~` + "`" + `\[\](){}]`

var escaped = regexp.MustCompile(escape)
var tokens = regexp.MustCompile(escape + "|(?m:^```\\n([\\s\\S]+?)\\n```$)|`([^`\\n]+)`" +
	`|\*\*((?:\\.|[^*\\])+)\*\*|\*((?:\\.|[^*\\])+)\*|~~((?:\\.|[^~\\])+)~~|\[((?:\\.|[^\]\\])+)\]\(([^)\n]*)\)`)
var variable = regexp.MustCompile(escape + `|\{\{([^{}]*)\}\}`)

func units(s string) int {
	n := 0
	for _, r := range s {
		n += utf16.RuneLen(r)
	}
	return n
}
func checkLength(s string, limit int) error {
	if n := utf8.RuneCountInString(s); n > limit {
		return &Problem{"TEXT_TOO_LONG", limit, n}
	}
	return nil
}
func Parse(source, format string, limit int) (Document, error) {
	source = strings.TrimSpace(strings.ReplaceAll(source, "\r\n", "\n"))
	if e := checkLength(source, limit); e != nil {
		return Document{}, e
	}
	d := Document{Text: source, Entities: []Entity{}}
	switch format {
	case "", "plain":
		return d, nil
	case "md1":
		d.Source = &source
	default:
		return Document{}, ErrInvalid
	}
	for _, v := range variable.FindAllStringSubmatch(source, -1) {
		if strings.HasPrefix(v[0], "{{") {
			return Document{}, &Problem{Code: "UNRESOLVED_VARIABLE"}
		}
	}
	var out strings.Builder
	last, offset := 0, 0
	for _, m := range tokens.FindAllStringSubmatchIndex(source, -1) {
		prefix := source[last:m[0]]
		out.WriteString(prefix)
		offset += units(prefix)
		last = m[1]
		if source[m[0]] == '\\' {
			out.WriteString(source[m[0]+1 : m[1]])
			offset++
			continue
		}
		for j, kind := range []string{"pre", "code", "bold", "italic", "strikethrough", "text_link"} {
			lo, hi := m[2*j+2], m[2*j+3]
			if lo < 0 {
				continue
			}
			v := source[lo:hi]
			if j >= 2 {
				v = escaped.ReplaceAllStringFunc(v, func(s string) string { return s[1:] })
			}
			entity := Entity{Type: kind, Offset: offset, Length: units(v)}
			if kind == "text_link" {
				raw := source[m[14]:m[15]]
				u, e := url.Parse(raw)
				if e != nil || u.Hostname() == "" || u.User != nil || (u.Scheme != "http" && u.Scheme != "https") || len(raw) > 2048 || strings.ContainsAny(raw, " \t\\") {
					return Document{}, &Problem{Code: "UNSAFE_LINK"}
				}
				entity.URL = raw
			}
			d.Entities = append(d.Entities, entity)
			offset += entity.Length
			out.WriteString(v)
			break
		}
	}
	out.WriteString(source[last:])
	d.Text = out.String()
	return d, nil
}

func quote(s string) string {
	var b strings.Builder
	for _, c := range s {
		if strings.ContainsRune("\\*~`[](){}", c) {
			b.WriteByte('\\')
		}
		b.WriteRune(c)
	}
	return b.String()
}

func Render(source, name, company string, number int64) (string, []string, error) {
	if e := checkLength(source, 4000); e != nil {
		return "", nil, e
	}
	for _, m := range tokens.FindAllStringSubmatch(source, -1) {
		for _, v := range []string{m[1], m[2], m[7]} {
			if strings.Contains(v, "{{") {
				return "", nil, ErrInvalid
			}
		}
	}
	missing := []string{}
	var problem error
	draft := variable.ReplaceAllStringFunc(source, func(v string) string {
		if v[0] == '\\' {
			return v
		}
		switch v {
		case "{{first_name}}":
			if name == "" {
				if len(missing) == 0 {
					missing = append(missing, "first_name")
				}
				return v
			}
			return quote(name)
		case "{{greeting}}":
			if name == "" {
				return "Здравствуйте!"
			}
			return "Здравствуйте, " + quote(name) + "!"
		case "{{company_name}}":
			return quote(company)
		case "{{ticket_number}}":
			return strconv.FormatInt(number, 10)
		default:
			problem = &Problem{Code: "UNKNOWN_VARIABLE"}
			return v
		}
	})
	if problem != nil {
		return "", nil, problem
	}
	return draft, missing, checkLength(draft, 4000)
}
