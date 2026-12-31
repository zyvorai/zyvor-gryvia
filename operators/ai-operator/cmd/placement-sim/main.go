// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// Command placement-sim runs a Janus cluster config and workload through the
// operator's real node-selection code. See pkg/placementsim for what is modelled.
//
//	placement-sim -config ../janus/configs/clusters/small_h100.yaml [-hardware ../janus/configs/hardware]
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"

	"sigs.k8s.io/yaml"

	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/placementsim"
)

func main() {
	cfg := flag.String("config", "", "Janus cluster YAML (required)")
	hw := flag.String("hardware", "", "Janus hardware profile dir (default: hardware_profiles_dir from the config)")
	workload := flag.String("workload", "", "workload YAML (default: workload.path from the config)")
	backfill := flag.Bool("backfill", true, "skip a job that does not fit and start later ones (Janus fifo does)")
	strategy := flag.String("strategy", "", "placement strategy: spread | pack | compact | fragmentation")
	compare := flag.Bool("compare", false, "replay spread, pack, compact and fragmentation independently")
	profile := flag.String("fragmentation-profile", "", "weighted future widths, e.g. 2:1,4:2,8:4")
	trace := flag.Bool("trace", false, "include per-job placement and forecast trace (requires -json)")
	asJSON := flag.Bool("json", false, "print JSON")
	flag.Parse()
	if *cfg == "" || (*compare && *strategy != "") || (*trace && !*asJSON) {
		flag.Usage()
		os.Exit(2)
	}
	if err := run(*cfg, *hw, *workload, *asJSON, *compare, placementsim.Options{Backfill: *backfill, Strategy: *strategy, FragmentationProfile: *profile, Trace: *trace}); err != nil {
		fmt.Fprintln(os.Stderr, "placement-sim:", err)
		os.Exit(1)
	}
}

func run(cfgPath, hwDir, wlPath string, asJSON, compare bool, opt placementsim.Options) error {
	raw, err := os.ReadFile(cfgPath)
	if err != nil {
		return err
	}
	var extra struct {
		Dir string `json:"hardware_profiles_dir"`
	}
	_ = yaml.Unmarshal(raw, &extra)
	base := filepath.Dir(cfgPath)
	if hwDir == "" && extra.Dir != "" {
		hwDir = filepath.Join(base, extra.Dir)
	}
	mem := map[string]int{}
	if hwDir != "" {
		files, _ := filepath.Glob(filepath.Join(hwDir, "*.yaml"))
		for _, f := range files {
			b, err := os.ReadFile(f)
			if err != nil {
				continue
			}
			var p struct {
				Name     string `json:"name"`
				MemoryGB int    `json:"memory_gb"`
			}
			if yaml.Unmarshal(b, &p) == nil && p.Name != "" {
				mem[p.Name] = p.MemoryGB
			}
		}
	}
	nodes, path, err := placementsim.ParseCluster(raw, mem)
	if err != nil {
		return err
	}
	if wlPath == "" {
		wlPath = filepath.Join(base, path)
	}
	wb, err := os.ReadFile(wlPath)
	if err != nil {
		return err
	}
	jobs, err := placementsim.ParseWorkload(wb)
	if err != nil {
		return err
	}
	if compare {
		results, err := placementsim.Compare(nodes, jobs, opt, nil)
		if err != nil {
			return err
		}
		if asJSON {
			return json.NewEncoder(os.Stdout).Encode(results)
		}
		fmt.Printf("%-15s %12s %12s %12s %10s %12s %12s\n", "strategy", "makespan", "mean wait", "p95 wait", "GPU util", "completed", "unsched")
		for _, row := range results {
			r := row.Result
			fmt.Printf("%-15s %12.2f %12.2f %12.2f %9.2f%% %12d %12d\n", row.Strategy, r.Makespan, r.MeanWait, r.P95Wait, r.GPUUtilization*100, r.JobsCompleted, r.Unschedulable)
		}
		fmt.Println("\nUse -compare -json for per-resource fragmentation and forecast metrics.")
		return nil
	}
	res, err := placementsim.Run(nodes, jobs, opt)
	if err != nil {
		return err
	}
	if asJSON {
		return json.NewEncoder(os.Stdout).Encode(res)
	}
	fmt.Printf("Gryvia placement-sim (real FindOptimalNodesHeld, fake client)\n  makespan:          %.2f\n  mean wait time:    %.2f\n  gpu utilization:   %.2f%%\n  jobs completed:    %d/%d\n  unschedulable:     %d\n  memory violations: %d\n",
		res.Makespan, res.MeanWait, res.GPUUtilization*100, res.JobsCompleted, res.JobsTotal, res.Unschedulable, res.MemoryViolation)
	fmt.Printf("  p50/p95/max wait: %.2f / %.2f / %.2f\n  peak queued:       %d\n  overreserved GPU-s: %.2f\n  forecast MAE:      %.2f (%d samples)\n",
		res.P50Wait, res.P95Wait, res.MaxWait, res.PeakQueued, res.OverreservedGPUSeconds, res.ForecastMAE, res.ForecastSamples)
	for _, m := range res.Fragmentation {
		fmt.Printf("  %s width=%d stranded=%.2f%% blocked=%.2fs\n", m.Resource, m.Width, m.StrandedFraction*100, m.NoFitSeconds)
	}
	return nil
}
