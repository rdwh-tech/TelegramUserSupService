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

func TestEditableRoundTripAndUTF16Boundaries(t *testing.T) {
	source := "👋 **А😊**\r\n*Б*"
	d, err := Parse(source, "md1", 20)
	if err != nil || d.Text != "👋 А😊\nБ" || len(d.Entities) != 2 ||
		d.Entities[0] != (Entity{Type: "bold", Offset: 3, Length: 3}) ||
		d.Entities[1] != (Entity{Type: "italic", Offset: 7, Length: 1}) {
		t.Fatal(d, err)
	}
	if src, format := Editable(d.Text, d.Source); src != "👋 **А😊**\n*Б*" || format != "md1" {
		t.Fatal(src, format)
	}
	plain, err := Parse("**{{unknown}}**", "plain", 20)
	if err != nil || string(plain.JSON()) != "[]" {
		t.Fatal(plain, err)
	}
	if src, format := Editable(plain.Text, plain.Source); src != "**{{unknown}}**" || format != "plain" {
		t.Fatal(src, format)
	}
}

func TestExpansionLimitsAndEscapedMarkers(t *testing.T) {
	for _, n := range []int{3999, 4000} {
		src, missing, err := Render(strings.Repeat("😊", n-len("{{first_name}}"))+"{{first_name}}", "abcdefghijklmno", "", 0)
		if n == 3999 {
			if err != nil || len(missing) != 0 || !strings.HasSuffix(src, "abcdefghijklmno") {
				t.Fatal(err)
			}
		} else {
			var problem *Problem
			if !errors.As(err, &problem) || problem.Error() != "TEXT_TOO_LONG" || problem.Limit != 4000 || problem.Actual != 4001 {
				t.Fatal(err)
			}
		}
	}
	src, missing, err := Render(`\{{first_name}} {{first_name}} {{first_name}}`, "", "", 1)
	if err != nil || len(missing) != 1 || missing[0] != "first_name" {
		t.Fatal(src, missing, err)
	}
	if _, err = Parse(src, "md1", 4000); err == nil || err.Error() != "UNRESOLVED_VARIABLE" {
		t.Fatal(err)
	}
}
func TestEscapedRangesAndSource(t *testing.T) {
	d, e := Parse("  \\* \\{{literal}} 👋 **hi**  ", "md1", 4000)
	if e != nil || d.Text != "* {{literal}} 👋 hi" || len(d.Entities) != 1 || d.Entities[0].Offset != 17 {
		t.Fatal(d, e)
	}
	source, format := Editable(d.Text, d.Source)
	if format != "md1" || source != *d.Source || len(d.JSON()) < 3 {
		t.Fatal(source, format)
	}
	if s, f := Editable("plain", nil); s != "plain" || f != "plain" {
		t.Fatal(s, f)
	}
	if _, _, e := Render("\\{{x}}", "", "", 0); e != nil {
		t.Fatal(e)
	}
}
