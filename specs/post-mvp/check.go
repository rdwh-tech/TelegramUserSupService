package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"strings"

	"github.com/getkin/kin-openapi/openapi3"
)

func main() {
	for _, p := range os.Args[1:] {
		d, e := openapi3.NewLoader().LoadFromFile(p)
		if e != nil {
			panic(e)
		}
		if e = d.Validate(context.Background()); e != nil {
			panic(e)
		}
		n := 0
		for _, v := range d.Paths.Map() {
			n += len(v.Operations())
		}
		ex := map[string]any{}
		file := strings.TrimSuffix(p, ".openapi.yaml") + ".examples.json"
		if b, err := os.ReadFile(file); err != nil {
			panic(err)
		} else {
			if err = json.Unmarshal(b, &ex); err != nil {
				panic(err)
			}
			for k, x := range ex {
				if err = d.Components.Schemas[k].Value.VisitJSON(x); err != nil {
					panic(k + err.Error())
				}
			}
		}
		fmt.Println(p, n, len(ex))
	}
}
