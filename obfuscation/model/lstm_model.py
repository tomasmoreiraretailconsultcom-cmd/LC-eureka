"""Black-box FiLM-Conditioned LSTM model with generic MLP heads."""

from typing import Tuple
import torch
import torch.nn as nn
import torch.nn.functional as F


class LifecycleLSTM(nn.Module):
    """High-capacity unidirectional FiLM-LSTM with generic MLP trajectory and milestone heads."""

    def __init__(
        self,
        num_fruits: int,
        num_stakeholders: int = 4,
        num_modes: int = 2,
        num_packaging: int = 4,
        static_dim: int = 6,
        dyn_dim: int = 8,
        hidden_size: int = 256,
        latent_dim: int = 128,
    ) -> None:
        super().__init__()
        self.num_fruits = num_fruits
        self.hidden_size = hidden_size
        self.latent_dim = latent_dim

        self.emb_fruit = nn.Embedding(num_fruits, 32)
        self.emb_stakeholder = nn.Embedding(num_stakeholders, 8)
        self.emb_mode = nn.Embedding(num_modes, 4)
        self.emb_pkg = nn.Embedding(num_packaging, 4)

        self.init_encoder = nn.Sequential(
            nn.Linear(32 + 8 + 4 + static_dim, 192),
            nn.SiLU(),
            nn.Linear(192, latent_dim),
            nn.SiLU(),
        )

        # Initial hidden and cell state projections for 2 LSTM layers
        self.h0_proj_1 = nn.Linear(latent_dim, hidden_size)
        self.c0_proj_1 = nn.Linear(latent_dim, hidden_size)
        self.h0_proj_2 = nn.Linear(latent_dim, hidden_size)
        self.c0_proj_2 = nn.Linear(latent_dim, hidden_size)

        # FiLM modulation generators per layer
        self.film_gamma_1 = nn.Linear(latent_dim, hidden_size)
        self.film_beta_1 = nn.Linear(latent_dim, hidden_size)
        self.film_gamma_2 = nn.Linear(latent_dim, hidden_size)
        self.film_beta_2 = nn.Linear(latent_dim, hidden_size)

        # Per-step input encoder + 2-layer causal LSTM backbone
        self.static_step_proj = nn.Linear(latent_dim, 32)
        self.step_encoder = nn.Sequential(nn.Linear(dyn_dim + 4 + 32, 128), nn.SiLU())
        self.lstm1 = nn.LSTM(input_size=128, hidden_size=hidden_size, batch_first=True)
        self.lstm2 = nn.LSTM(input_size=hidden_size, hidden_size=hidden_size, batch_first=True)

        # Generic MLP readouts (no physics ops in exported ONNX graph)
        self.seq_head = nn.Sequential(nn.Linear(hidden_size, 128), nn.SiLU(), nn.Linear(128, 11))
        self.attn_pool = nn.Linear(hidden_size, 1)
        self.milestone_head = nn.Sequential(
            nn.Linear(hidden_size * 2 + latent_dim, 128),
            nn.SiLU(),
            nn.Linear(128, 2),
        )

    def forward(
        self,
        fruit_id: torch.Tensor,
        stakeholder_id: torch.Tensor,
        mode_id: torch.Tensor,
        static_cont: torch.Tensor,
        dyn_cont: torch.Tensor,
        pkg_id: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        z_in = torch.cat(
            [self.emb_fruit(fruit_id), self.emb_stakeholder(stakeholder_id), self.emb_mode(mode_id), static_cont],
            dim=-1,
        )
        z_static = self.init_encoder(z_in)

        h0_1 = torch.tanh(self.h0_proj_1(z_static)).unsqueeze(0)
        c0_1 = torch.tanh(self.c0_proj_1(z_static)).unsqueeze(0)
        h0_2 = torch.tanh(self.h0_proj_2(z_static)).unsqueeze(0)
        c0_2 = torch.tanh(self.c0_proj_2(z_static)).unsqueeze(0)

        gamma_1 = (1.0 + 0.5 * torch.tanh(self.film_gamma_1(z_static))).unsqueeze(1)
        beta_1 = self.film_beta_1(z_static).unsqueeze(1)
        gamma_2 = (1.0 + 0.5 * torch.tanh(self.film_gamma_2(z_static))).unsqueeze(1)
        beta_2 = self.film_beta_2(z_static).unsqueeze(1)

        static_step = self.static_step_proj(z_static).unsqueeze(1).expand(-1, dyn_cont.size(1), -1)
        step_feat = self.step_encoder(torch.cat([dyn_cont, self.emb_pkg(pkg_id), static_step], dim=-1))

        out1, _ = self.lstm1(step_feat, (h0_1, c0_1))
        out1_film = gamma_1 * out1 + beta_1
        out2, _ = self.lstm2(out1_film, (h0_2, c0_2))
        h_seq = gamma_2 * out2 + beta_2 + out1_film

        seq_out = self.seq_head(h_seq)
        attn_weights = F.softmax(self.attn_pool(h_seq), dim=1)
        pooled = torch.sum(attn_weights * h_seq, dim=1)
        milestone_out = self.milestone_head(torch.cat([pooled, h_seq[:, -1, :], z_static], dim=-1))
        return seq_out, milestone_out
