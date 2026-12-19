package richtext

import (
	"errors"
	"strings"
	"testing"
)

func TestParse(t *testing.T) {
	for _, c := range []struct{ source, text, kind string }{
		{"**Привет**", "Привет", "bold"}, {"*a*", "a", "italic"}, {"~~x~~", "x", "strikethrough"}, {"`**a**`", "**a**", "code"}, {"```\nx\n```", "x", "pre"}, {"[a](https://a.com)", "a", "text_link"},
	} {
		d, e := Parse("👋\n"+c.source, "md1", 4000)
		if e != nil || d.Text != "👋\n"+c.text || len(d.Entities) != 1 || d.Entities[0].Offset != 3 || d.Entities[0].Type != c.kind {
			t.Fatal(c, d, e)
		}
	}
	for _, v := range []string{"[a](javascript:x)", "[a](https://a:b@x)", "{{x}}"} {
		if _, e := Parse(v, "md1", 4000); e == nil {
			t.Fatal(v)
		}
	}
	if d, e := Parse("**x**", "", 20); e != nil || d.Text != "**x**" {
		t.Fatal(d, e)
	}
	if _, e := Parse("abc", "md1", 1); e == nil {
		t.Fatal("length")
	}
	if _, e := Parse("abc", "html", 10); !errors.Is(e, ErrInvalid) {
		t.Fatal(e)
	}
}
func TestRender(t *testing.T) {
	name := "A_*[]()~`{{x}}"
	src, missing, e := Render("**{{greeting}}** {{first_name}} {{company_name}} №{{ticket_number}}", name, "T", 12)
	d, err := Parse(src, "md1", 4000)
	if e != nil || err != nil || len(missing) > 0 || d.Text != "Здравствуйте, "+name+"! "+name+" T №12" {
		t.Fatal(src, d, e, err)
	}
	src, missing, e = Render("{{greeting}} {{first_name}}", "", "T", 12)
	if e != nil || len(missing) != 1 || src != "Здравствуйте! {{first_name}}" {
		t.Fatal(src, missing, e)
	}
	for _, v := range []string{"{{bad}}", "`{{first_name}}`", "[x](https://a/{{first_name}})", strings.Repeat("x", 4001)} {
		if _, _, e := Render(v, "N", "C", 1); e == nil {
			t.Fatal(v)
		}
	}
}
